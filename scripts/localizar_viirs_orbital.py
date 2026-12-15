#!/usr/bin/env python3
"""INT006.1: coarse VIIRS localization inside an orbit-derived search disk.
No NASA target coordinates are used for search. Requires existing INT004 scripts.
"""
import argparse
import csv
import hashlib
import json
import math
import tempfile
from pathlib import Path

import cv2
import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import reproject, Resampling, transform_bounds
from pyproj import CRS, Transformer, Geod
from PIL import Image, ImageDraw

VERSION = 'INT006.1-v1'
DATASET = 'NOAA/VIIRS/DNB/MONTHLY_V1/VCMSLCFG'
GEOD = Geod(ellps='WGS84')


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + '\n')


def sha256(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def viirs_cache(cache, bbox, year, project):
    from generar_referencia_regional import download_viirs, read_viirs
    spec = dict(dataset=DATASET, bbox=bbox, year=year, project=project,
                aggregation='INT004 annual cf_cvg weighted native grid')
    key = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:20]
    cache.mkdir(parents=True, exist_ok=True)
    target = cache/key
    if target.exists():
        manifest = json.loads((target/'manifest.json').read_text())
        if manifest['configuration'] != spec or any(sha256(target/n) != h for n,h in manifest['files_sha256'].items()):
            raise ValueError('Cache VIIRS inconsistente; no se sobrescribe.')
        read_viirs(target, bbox)
        print('CACHE VIIRS verificada:', target, flush=True)
    else:
        with tempfile.TemporaryDirectory(dir=cache, prefix='.int006_') as d:
            tmp = Path(d)/'data'; tmp.mkdir()
            download_viirs(tmp, bbox, year, project)
            read_viirs(tmp, bbox)
            write_json(tmp/'manifest.json', dict(configuration=spec, files_sha256={p.name:sha256(p) for p in tmp.iterdir()}))
            tmp.rename(target)
    return target/'VIIRS.tif'


def metric_reference(path, geometry, resolution):
    lon, lat = geometry['subsatellite_lon_lat']
    crs = CRS.from_proj4(f'+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs')
    radius = geometry['image_envelope_max_radius_km']*1000
    half = math.ceil(radius/resolution)*resolution
    n = 2*round(half/resolution)+1
    if n > 2501:
        raise ValueError('Rejilla de busqueda demasiado grande; aumenta --res.')
    transform = from_origin(-half-resolution/2, half+resolution/2, resolution, resolution)
    data = np.full((n,n), np.nan, np.float32)
    with rasterio.open(path) as src:
        reproject(rasterio.band(src,1), data, src_transform=src.transform, src_crs=src.crs,
                  src_nodata=src.nodata, dst_transform=transform, dst_crs=crs,
                  dst_nodata=np.nan, resampling=Resampling.average)
    valid = np.isfinite(data)
    if not valid.any():
        raise ValueError('VIIRS sin cobertura valida.')
    # Negative radiance is background here, not missing coverage.
    log = np.log1p(np.maximum(np.where(valid,data,0),0)).astype(np.float32)
    y,x = np.ogrid[:n,:n]
    disk = ((x-n//2)*resolution)**2 + ((y-n//2)*resolution)**2 <= (geometry['camera_center_max_radius_km']*1000)**2
    return log, valid, disk, crs, transform


def photo_gray(path, camera):
    gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
    if gray is None or gray.shape != (camera['height_px'],camera['width_px']):
        raise ValueError('JPEG ausente o dimensiones no coincidentes con INT005.4')
    return gray


def base_template(gray, footprint, resolution, scale):
    w,h = [max(7, 2*round(km*1000*scale/resolution/2)+1) for km in footprint]
    if max(w,h)>401:
        raise ValueError('Plantilla demasiado grande para esta fase.')
    small = cv2.resize(gray.astype(np.float32), (w,h), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small,(0,0),0.6,borderType=cv2.BORDER_REPLICATE)
    lo,hi = np.percentile(small,[1,99.8])
    if hi-lo < 0.01:
        raise ValueError('Imagen reducida sin contraste.')
    return np.log1p(9*np.clip((small-lo)/(hi-lo),0,1)).astype(np.float32)


def rotated_template(base, angle):
    h,w = base.shape
    side = 2*math.ceil(math.hypot(w,h)/2)+3
    center = (side-1)/2
    mat = cv2.getRotationMatrix2D(((w-1)/2,(h-1)/2),float(angle),1)
    mat[:,2] += [center-(w-1)/2,center-(h-1)/2]
    values = cv2.warpAffine(base,mat,(side,side),flags=cv2.INTER_LINEAR)
    mask = cv2.warpAffine(np.ones_like(base),mat,(side,side),flags=cv2.INTER_LINEAR)>0.999
    # Keep a symmetric odd crop around the optical center.
    yy,xx=np.nonzero(mask)
    rx=int(max(abs(xx-center))); ry=int(max(abs(yy-center))); c=int(center)
    values=values[c-ry:c+ry+1,c-rx:c+rx+1].copy()
    mask=mask[c-ry:c+ry+1,c-rx:c+rx+1].copy().astype(np.float32)
    return values,mask


def zncc(reference, ref2, validf, template, mask):
    # Pearson correlation over the rotated rectangle; require full valid support.
    n=float(mask.sum())
    t=(template-float((template*mask).sum()/n))*mask
    t2=float(np.sum(t*t))
    if n<20 or t2<=1e-8:
        raise ValueError('Plantilla degenerada.')
    corr=lambda x,k: cv2.matchTemplate(x,k,cv2.TM_CCORR)
    support=corr(validf,mask)
    sums=corr(reference,mask)
    squares=corr(ref2,mask)
    cross=corr(reference,t)
    variance=np.maximum(squares-sums*sums/n,0)
    okay=(support>=n-0.1)&(variance/n>=0.03**2)
    result=np.full(support.shape,-np.inf,np.float32)
    result[okay]=np.clip(cross[okay]/np.sqrt(variance[okay]*t2),-1,1)
    return result


def search(gray, footprint, resolution, ref, valid, disk, scales, angle_step, verbose=True):
    best=np.full(ref.shape,-np.inf,np.float32)
    best_angle=np.full(ref.shape,-1,np.int16)
    best_scale=np.full(ref.shape,-1,np.int16)
    ref2=ref*ref; validf=valid.astype(np.float32)
    for i,scale in enumerate(scales):
        base=base_template(gray,footprint,resolution,scale)
        for angle in range(0,360,angle_step):
            t,m=rotated_template(base,angle)
            h,w=t.shape
            if h>ref.shape[0] or w>ref.shape[1]:
                continue
            scores=zncc(ref,ref2,validf,t,m)
            sl=np.s_[h//2:h//2+scores.shape[0],w//2:w//2+scores.shape[1]]
            improve=(scores>best[sl])&disk[sl]&np.isfinite(scores)
            best[sl][improve]=scores[improve]
            best_angle[sl][improve]=angle
            best_scale[sl][improve]=i
        if verbose:
            print(f'Escala {scale:g}: {base.shape[1]} x {base.shape[0]} px; mejor NCC acumulada {float(best.max()):.4f}',flush=True)
    if not np.isfinite(best).any():
        raise ValueError('Sin posiciones con soporte y contraste VIIRS validos.')
    return best,best_angle,best_scale


def peaks(best, count, separation_px):
    remaining=best.copy()
    out=[]
    r=math.ceil(separation_px)
    for _ in range(count):
        row,col=np.unravel_index(np.argmax(remaining),remaining.shape)
        value=float(remaining[row,col])
        if not math.isfinite(value): break
        out.append((int(row),int(col),value))
        y0,y1=max(0,row-r),min(best.shape[0],row+r+1)
        x0,x1=max(0,col-r),min(best.shape[1],col+r+1)
        yy,xx=np.ogrid[y0:y1,x0:x1]
        block=remaining[y0:y1,x0:x1]
        block[(yy-row)**2+(xx-col)**2<=separation_px**2]=-np.inf
    return out


def write_tif(path, a, transform, crs, nodata):
    with rasterio.open(path,'w',driver='GTiff',width=a.shape[1],height=a.shape[0],count=1,
                       dtype='float32',crs=crs,transform=transform,nodata=nodata,compress='deflate') as dst:
        dst.write(a.astype(np.float32),1)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--geometry',type=Path,required=True)
    p.add_argument('--photos-dir',type=Path,required=True)
    p.add_argument('--photo',required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--gee-project',default='iss-georef-research-rpz')
    p.add_argument('--cache',type=Path,default=Path.home()/'ISS_GeoRef_Proyecto/datos/viirs_busqueda')
    p.add_argument('--res',type=float,default=500)
    p.add_argument('--angle-step',type=int,default=15)
    p.add_argument('--scales',type=float,nargs='+',default=[1,1.1,1.25,1.4])
    p.add_argument('--top',type=int,default=20)
    p.add_argument('--separation-km',type=float,default=15)
    p.add_argument('--contraste',type=Path,help='Optional NASA center evaluation, loaded only after ranking')
    p.add_argument('--viirs-local',type=Path,help='Offline test raster covering search area')
    a=p.parse_args()
    if not (math.isfinite(a.res) and 300<=a.res<=2000 and 1<=a.angle_step<=90 and 360%a.angle_step==0
            and all(math.isfinite(s) and 0.5<=s<=2 for s in a.scales) and 1<=a.top<=100 and a.separation_km>0):
        p.error('Parametros de busqueda no validos.')
    g=json.loads(a.geometry.read_text())['photos'][a.photo]
    bbox=g['image_envelope_bbox_wsen']; year=int(g['capture_utc'][:4])
    if not (-180<bbox[0]<bbox[2]<180 and -80<bbox[1]<bbox[3]<84):
        raise ValueError('Esta version no admite antimeridiano ni polos.')
    gray=photo_gray(a.photos_dir/(a.photo+'.JPG'),g['camera'])
    path=a.viirs_local or viirs_cache(a.cache,bbox,year,a.gee_project)
    with rasterio.open(path) as src:
        bounds=transform_bounds(src.crs,'EPSG:4326',*src.bounds,densify_pts=41)
        if bounds[0]>bbox[0]+1e-8 or bounds[1]>bbox[1]+1e-8 or bounds[2]<bbox[2]-1e-8 or bounds[3]<bbox[3]-1e-8:
            raise ValueError('VIIRS no cubre toda la envolvente orbital.')
    ref,valid,disk,crs,tr=metric_reference(path,g,a.res)
    print(f'Rejilla de busqueda: {ref.shape[1]} x {ref.shape[0]}, {a.res:g} m; validos {valid.sum()}',flush=True)
    best,angles,scales=search(gray,g['nadir_footprint_approx_km'],a.res,ref,valid,disk,a.scales,a.angle_step)
    inv=Transformer.from_crs(crs,4326,always_xy=True)
    rows=[]; features=[]
    for rank,(r,c,score) in enumerate(peaks(best,a.top,a.separation_km*1000/a.res),1):
        x,y=tr*(c+0.5,r+0.5); lon,lat=inv.transform(x,y)
        scale=a.scales[int(scales[r,c])]
        # Conservative square in local metric coordinates, for a later detailed search.
        half=math.hypot(*g['nadir_footprint_approx_km'])*1000*scale/2+6000
        xs=[x-half,x+half,x+half,x-half,x-half]; ys=[y-half,y-half,y+half,y+half,y-half]
        ll,lt=inv.transform(xs,ys)
        cb=transform_bounds(crs,'EPSG:4326',x-half,y-half,x+half,y+half,densify_pts=21)
        row=dict(rank=rank,lon=float(lon),lat=float(lat),ncc=score,rotation_ccw_deg=int(angles[r,c]),scale=scale,
                 distance_from_nadir_km=math.hypot(x,y)/1000,bbox_wsen=list(cb))
        rows.append(row)
        features.append(dict(type='Feature',properties={k:v for k,v in row.items() if k!='bbox_wsen'},geometry=dict(type='Point',coordinates=[lon,lat])))
        features.append(dict(type='Feature',properties=dict(rank=rank,kind='approximate_detail_region'),geometry=dict(type='Polygon',coordinates=[[list(z) for z in zip(ll,lt)]])))
        if rank<=10:
            print(f'{rank:02d}: lon {lon:.5f}, lat {lat:.5f}, NCC {score:.4f}, giro {row["rotation_ccw_deg"]}, escala {scale:g}')
    a.out.mkdir(parents=True,exist_ok=False)
    write_json(a.out/'candidatos.json',dict(version=VERSION,photo=a.photo,year=year,viirs_path=str(path.resolve()),viirs_sha256=sha256(path),
               photo_sha256=sha256(a.photos_dir/(a.photo+'.JPG')),geometry_sha256=sha256(a.geometry),res_m=a.res,scales=a.scales,
               angle_step_deg=a.angle_step,separation_km=a.separation_km,preprocessing='grayscale area average, sigma .6, p1-p99.8, log1p; VIIRS log1p nonnegative',
               metric_crs=crs.to_wkt(),candidates=rows,limitations='Similarity only, unknown attitude, isotropic scales, 30 degree prior from geometry, no absolute validation; full valid template support required.'))
    with (a.out/'candidatos.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    write_json(a.out/'candidatos.geojson',dict(type='FeatureCollection',features=features))
    write_tif(a.out/f'VIIRS_log_{a.res:g}m.tif',np.where(valid,ref,-9999),tr,crs,-9999)
    write_tif(a.out/'mapa_NCC.tif',np.where(np.isfinite(best),best,-9999),tr,crs,-9999)
    # Visual diagnostic with candidate centers on the reference (not a georeferenced ISS result).
    image=Image.fromarray(np.uint8(255*np.clip(ref/max(0.1,float(np.percentile(ref[valid],99.8))),0,1))).convert('RGB')
    draw=ImageDraw.Draw(image)
    for row in rows:
        x,y=Transformer.from_crs(4326,crs,always_xy=True).transform(row['lon'],row['lat'])
        col,r=(~tr)*(x,y); draw.ellipse((col-5,r-5,col+5,r+5),outline='red',width=2); draw.text((col+6,r-5),str(row['rank']),fill='yellow',stroke_width=1,stroke_fill='black')
    image.save(a.out/'candidatos_vista.png')
    if a.contraste:
        # This file is deliberately read after persisting the blind ranking.
        truth=json.loads(a.contraste.read_text())[a.photo]['nasa_approximate_center_lon_lat']
        distances=[]
        for row in rows:
            _,_,d=GEOD.inv(row['lon'],row['lat'],*truth)
            w,s,e,n=row['bbox_wsen']; inside=w<=truth[0]<=e and s<=truth[1]<=n
            distances.append(dict(rank=row['rank'],distance_km=d/1000,nasa_center_in_bbox=inside))
        evaluation=dict(nasa_approximate_center=truth,nearest_candidate=min(distances,key=lambda z:z['distance_km']),
                        candidates_containing_nasa_center=[z['rank'] for z in distances if z['nasa_center_in_bbox']],distances=distances,
                        note='Approximate catalogue center, not independent precise georeferencing control; not used in ranking.')
        write_json(a.out/'contraste_post_busqueda.json',evaluation)
        print('CONTRASTE POST-BUSQUEDA:',json.dumps({k:v for k,v in evaluation.items() if k!='distances'}))
    print('RESULTADOS:',a.out)


if __name__=='__main__':
    main()
