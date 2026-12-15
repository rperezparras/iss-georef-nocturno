#!/usr/bin/env python3
"""INT003.1: sample the saved INT002 homography, then export directly from JPEG.
No new matching, no geometric refit, no TPS, no second resampling.
Run from iss-georef-desarrollo with PYTHONPATH set to that directory.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

import cv2
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.crs import CRS
from rasterio.enums import ColorInterp
from rasterio.warp import calculate_default_transform
from rasterio.windows import Window


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def project(H, xy):
    p = np.asarray(xy, dtype=np.float64)
    a = p @ H[:, :2].T + H[:, 2]
    result = np.full(a[..., :2].shape, np.nan, dtype=np.float64)
    good = np.isfinite(a).all(axis=-1) & (np.abs(a[..., 2]) > 1e-14)
    np.divide(a[..., :2], a[..., 2, None], out=result, where=good[..., None])
    return result


def valid_pixels(p, mask):
    h, w = mask.shape
    p = np.asarray(p)
    valid = (np.isfinite(p).all(axis=-1) & (p[..., 0] >= -.5) &
             (p[..., 0] < w-.5) & (p[..., 1] >= -.5) & (p[..., 1] < h-.5))
    x = np.zeros(valid.shape, dtype=np.int64)
    y = np.zeros_like(x)
    x[valid] = np.floor(p[..., 0][valid]+.5).astype(np.int64)
    y[valid] = np.floor(p[..., 1][valid]+.5).astype(np.int64)
    valid &= mask[y, x]
    return valid, x, y


def verify_H(H, shape):
    h,w = shape
    if H.shape != (3,3) or not np.isfinite(H).all() or np.linalg.matrix_rank(H) != 3:
        raise ValueError('Homografia invalida.')
    corners = np.array([[-.5,-.5,1.],[w-.5,-.5,1.],[w-.5,h-.5,1.],[-.5,h-.5,1.]])
    z = corners @ H[2]
    if not ((np.all(z>0) or np.all(z<0)) and np.min(np.abs(z))>1e-8*np.max(np.abs(z))):
        raise ValueError('Homografia con polo o singularidad dentro de la foto.')


def grid_points(src, ref, H, observed, out, nx, ny):
    from iss_georef.core import Point, save_points
    xx, yy = np.meshgrid(np.linspace(0,src.w-1,nx),np.linspace(0,src.h-1,ny))
    p = np.column_stack((xx.ravel(), yy.ravel()))
    q = project(H,p)
    valid = valid_pixels(p,src.mask)[0] & valid_pixels(q,ref.mask)[0]
    hull = cv2.convexHull(observed.astype(np.float32))
    inside = np.array([cv2.pointPolygonTest(hull,tuple(map(float,v)),False)>=0 for v in p])
    ll = np.full_like(p,np.nan)
    ll[valid] = ref.pixel_to_ll(q[valid])
    if not np.isfinite(ll[valid]).all() or not valid.any():
        raise ValueError('Rejilla sin nodos geograficos validos.')
    # Coordinate-convention check, including the half-pixel offset of the affine.
    error = np.linalg.norm(ref.ll_to_pixel(ll[valid])-q[valid],axis=1)
    if error.max()>1e-4:
        raise ValueError('Error de ida y vuelta de coordenadas de la rejilla.')
    points = []
    with (out/'rejilla_completa.csv').open('w',newline='',encoding='utf-8') as f:
        wr = csv.writer(f)
        wr.writerow(['col','row','iss_x_center','iss_y_center','ref_x_center','ref_y_center',
                     'lon','lat','valid','inside_fit_hull','origin'])
        for i in range(len(p)):
            status = 'outside_valid_support' if not valid[i] else ('homography_grid_interpolation' if inside[i] else 'homography_grid_extrapolation')
            wr.writerow([i%nx,i//nx,*p[i],*q[i],*(ll[i] if valid[i] else ('','')),
                         int(valid[i]),int(inside[i]),status])
            if valid[i]:
                points.append(Point(*map(float,(*p[i],*ll[i])),enabled=bool(inside[i]),
                                    role='fit',origin=status,confidence=0.0))
    # All valid nodes are retained, but QGIS enables only nodes inside the fit hull.
    # They are samples of H, not observed matches and never used to fit/export H.
    save_points(out/'rejilla_derivada_NO_VALIDADA.points',points)
    return dict(nx=nx,ny=ny,total=len(p),valid=int(valid.sum()),
                inside_fit_hull=int((valid&inside).sum()),outside_fit_hull=int((valid&~inside).sum()),
                rejected=int((~valid).sum()),roundtrip_max_ref_px=float(error.max()))


def export_raster(src, ref, H, out):
    if src.data.dtype != np.uint8 or len(src.data)!=3 or src.color_names!=['red','green','blue']:
        raise ValueError('INT003.1 requiere foto RGB uint8; no convierte niveles radiometricos.')
    if ref.crs is None or not ref.crs.is_projected:
        raise ValueError('La referencia de la homografia debe tener CRS proyectado.')
    crs=CRS.from_epsg(4326)
    with rasterio.open(ref.path) as ds:
        t,w,h=calculate_default_transform(ds.crs,crs,ds.width,ds.height,*ds.bounds)
    if w<1 or h<1 or w*h>60_000_000:
        raise ValueError('Rejilla WGS84 invalida o superior a 60 megapixeles.')
    transformer=Transformer.from_crs(crs,ref.crs,always_xy=True)
    invaff=~ref.transform
    invH=np.linalg.inv(H)
    cols=np.arange(w,dtype=np.float64)+.5
    samples=[]
    nvalid=0
    path=out/'registered_WGS84.tif'
    profile=dict(driver='GTiff',width=w,height=h,count=3,dtype='uint8',crs=crs,
                 transform=t,compress='deflate',tiled=True,blockxsize=256,blockysize=256,photometric='RGB')
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        with rasterio.open(path,'w',**profile) as ds:
            ds.colorinterp=(ColorInterp.red,ColorInterp.green,ColorInterp.blue)
            ds.update_tags(geometry='saved homography in native reference pixel centres',
                           resampling='direct nearest neighbour from original',
                           accuracy='not independently validated')
            for row in range(0,h,128):
                rows=np.arange(row,min(h,row+128),dtype=np.float64)+.5
                c,r=np.meshgrid(cols,rows)
                lon,lat=t*(c,r)
                e,n=transformer.transform(lon,lat)
                u,v=invaff*(e,n)
                q=np.stack((u-.5,v-.5),axis=-1)
                p=project(invH,q)
                valid,x,y=valid_pixels(p,src.mask)
                valid &= valid_pixels(q,ref.mask)[0]
                data=np.zeros((3,len(rows),w),dtype=np.uint8)
                data[:,valid]=src.data[:,y[valid],x[valid]]
                win=Window(0,row,w,len(rows))
                ds.write(data,window=win)
                ds.write_mask(valid.astype(np.uint8)*255,window=win)
                nvalid+=int(valid.sum())
                positions=np.flatnonzero(valid.ravel())
                if positions.size:
                    for pos in positions[np.linspace(0,len(positions)-1,min(5,len(positions)),dtype=int)]:
                        iy,ix=np.unravel_index(pos,valid.shape)
                        samples.append((row+iy,ix,src.data[:,y[iy,ix],x[iy,ix]].copy()))
    if nvalid==0:
        raise ValueError('Exportacion sin pixeles validos.')
    with rasterio.open(path) as ds:
        if ds.crs!=crs or ds.count!=3 or ds.dtypes!=('uint8',)*3 or ds.nodata is not None or ds.transform!=t:
            raise ValueError('Metadatos de salida inesperados.')
        # Full mask count; sampled RGB values survive writing and reading exactly.
        if int(np.count_nonzero(ds.dataset_mask()))!=nvalid:
            raise ValueError('Mascara de salida incoherente.')
        for row,col,expected in samples:
            window=Window(col,row,1,1)
            if not np.array_equal(ds.read(window=window)[:,0,0],expected) or ds.dataset_mask(window=window)[0,0]!=255:
                raise ValueError('Valor RGB o mascara alterado durante escritura.')
        bounds=list(ds.bounds)
    return dict(crs='EPSG:4326',width=w,height=h,transform=list(t)[:6],bounds=bounds,
                degrees_per_pixel=[abs(t.a),abs(t.e)],dtype='uint8',bands=3,nodata=None,
                mask='internal; source valid AND reference valid; black remains valid',
                valid_pixels=nvalid,valid_fraction=nvalid/(w*h),rgb_samples_verified=len(samples),
                resampling='nearest; one direct sampling of original JPEG')


def run(result, out, nx, ny):
    import iss_georef
    from iss_georef.core import Raster, load_points, project as core_project
    package=Path(iss_georef.__file__).resolve().parent
    if package.parent.name!='iss-georef-desarrollo' or iss_georef.__version__!='0.85.22+lightglue.int002':
        raise ValueError('Ejecute desde la copia INT002 de desarrollo, con PYTHONPATH="$PWD".')
    if not (2<=nx<=100 and 2<=ny<=100):raise ValueError('Rejilla: 2 a 100 nodos por eje.')
    result=result.resolve();out=out.resolve()
    if out.exists():raise FileExistsError(f'No se sobrescribe {out}')
    report_path=result/'report.json'; points_path=result/'control.points.json'
    report=json.loads(report_path.read_text(encoding='utf-8'))
    if report.get('version')!=iss_georef.__version__ or report.get('model')!='homography' or report.get('lightglue_matching',{}).get('method')!='superpoint_lightglue':
        raise ValueError('Se requiere un resultado INT002 LightGlue con homografia.')
    H=np.asarray(report['H_source_to_reference'],dtype=np.float64)
    if not np.array_equal(H,np.asarray(report['transform']['matrix'],dtype=np.float64)):
        raise ValueError('Matrices del informe incompatibles.')
    src=Raster(report['source']);ref=Raster(report['reference'],reference=True)
    if list(src.mask.shape)!=report['source_shape'] or ref.crs is None or str(ref.crs)!=report['output_crs'] or report['output_scale']!=1:
        raise ValueError('Geometria de las entradas no coincide con INT002.')
    verify_H(H,src.mask.shape)
    points=load_points(points_path)
    active=[p for p in points if p.enabled and p.role=='fit']
    if len(active)!=report['fit_count'] or len(active)<4 or any(p.origin!='superpoint_lightglue' for p in active):
        raise ValueError('Puntos de ajuste no coinciden con INT002.')
    observed=np.array([[p.x,p.y] for p in active]);q=ref.ll_to_pixel([[p.lon,p.lat] for p in active])
    pred=project(H,observed)
    if not np.allclose(pred,core_project(H,observed),atol=1e-7,rtol=0):
        raise ValueError('Convencion de homografia incompatible con ISS GeoRef.')
    rmse=float(np.sqrt(np.mean(np.sum((pred-q)**2,axis=1))))
    if not np.isclose(rmse,report['fit_rmse_ref_px'],atol=1e-5,rtol=0):
        raise ValueError('El residual interno no reproduce el informe de INT002.')
    print(f'Homografia INT002 verificada: {len(active)} GCP observados, RMSE interno {rmse:.6f} px.',flush=True)
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.int003_',dir=out.parent) as tmp:
        stage=Path(tmp)/'result';stage.mkdir()
        g=grid_points(src,ref,H,observed,stage,nx,ny)
        print('Rejilla:',json.dumps(g),flush=True)
        raster=export_raster(src,ref,H,stage)
        for name in ('control.points','control.points.json'):
            shutil.copy2(result/name,stage/('observados_'+name))
        meta=dict(status='needs_review',experiment='INT003.1',base_version=iss_georef.__version__,
                  input_result=str(result),source=src.path,reference=ref.path,reference_crs=str(ref.crs),
                  reference_transform=list(ref.transform)[:6],source_shape=list(src.mask.shape),
                  reference_shape=list(ref.mask.shape),H_source_to_reference=H.tolist(),
                  homography_domain='original ISS pixel centres to native projected reference pixel centres',
                  output_mapping='WGS84 output pixel centre -> projected CRS -> native reference pixel centre -> inverse H -> original ISS nearest pixel',
                  observed_fit_count=len(active),fit_rmse_ref_px=rmse,independent_validation=False,
                  grid=g,raster=raster,sha256={str(p):sha256(p) for p in (src.path,ref.path,report_path,points_path)},
                  limitations=['No geometric refit from the derived grid; no independent checks.',
                               'Outside observed fit convex hull remains extrapolation; derived points outside hull disabled for QGIS.',
                               'Output is bounded by the reference region and both valid masks.',
                               'Nearest neighbour preserves decoded RGB samples, not calibrated radiance or all original pixels.',
                               'Reference CRS to WGS84 is a separate coordinate conversion; H itself remains projected.'])
        (stage/'report_INT003.json').write_text(json.dumps(meta,indent=2,allow_nan=False)+'\n',encoding='utf-8')
        if out.exists():raise FileExistsError(out)
        stage.rename(out)
    print('GeoTIFF:',json.dumps(raster,indent=2),flush=True)
    print('RESULTADOS:',out)
    return meta


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('resultado',type=Path)
    ap.add_argument('--out',required=True,type=Path)
    ap.add_argument('--nx',type=int,default=25)
    ap.add_argument('--ny',type=int,default=17)
    a=ap.parse_args()
    run(a.resultado,a.out,a.nx,a.ny)
