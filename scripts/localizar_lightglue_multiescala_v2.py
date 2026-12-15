#!/usr/bin/env python3
"""INT006.3: offline detailed search with optional covering-cache reuse.
Uses the INT002 backend; no downloads of geographical data, no code patches.
All observed coordinates returned to the native complete reference before export.
"""
import argparse
import gc
import hashlib
import json
import math
from pathlib import Path

import cv2
import numpy as np
import rasterio
from pyproj import Transformer

VERSION = 'INT006.3-v2'
MAX_CACHE_SHIFT_AXIS_M = 1000.
MIN_CACHE_VALID_FRACTION = .90
MIN_INLIERS = 30
MIN_SOURCE_HULL = .10
MIN_REFERENCE_HULL = .02
THRESHOLD = 9.
CROP_FACTORS = (.85, 1., 1.15)


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2, allow_nan=False)+'\n')


def scale_points(p, old, new):
    return (np.asarray(p, np.float64)+.5)*np.array(new[::-1])/np.array(old[::-1])-.5


def rotate_preview(a, angle):
    h,w=a.shape
    mat=cv2.getRotationMatrix2D(((w-1)/2,(h-1)/2),float(angle),1.)
    corners=np.array([[0,0],[w-1,0],[w-1,h-1],[0,h-1]],float)
    q=corners@mat[:,:2].T+mat[:,2]
    lo=q.min(0); hi=q.max(0)
    ow,oh=np.ceil(hi-lo+1-1e-9).astype(int)
    mat[:,2]+=(np.array([ow-1,oh-1])-hi-lo)/2
    rot=cv2.warpAffine(a,mat,(int(ow),int(oh)),flags=cv2.INTER_LINEAR)
    return rot, cv2.invertAffineTransform(mat)


def crop_window(shape, center, side_m, res):
    h,w=shape
    n=max(1,round(side_m/res))
    cw,ch=min(n,w),min(n,h)
    x=int(np.clip(round(center[0]-(cw-1)/2),0,w-cw))
    y=int(np.clip(round(center[1]-(ch-1)/2),0,h-ch))
    return x,y,cw,ch


def verify_cached_windows(reference_dir, candidate, nominal_km):
    """Use exactly the same crop_window as search_reference; no resampling/padding."""
    from rasterio.windows import Window
    details = []
    signature = None
    for name in ('OSM.tif', 'OSM_VIIRS.tif'):
        with rasterio.open(reference_dir/name) as ds:
            tr = ds.transform
            if (ds.crs is None or not ds.crs.is_projected or ds.count != 1
                or not np.isclose(ds.crs.linear_units_factor[1],1.)
                or abs(tr.b)>1e-10 or abs(tr.d)>1e-10
                or not np.isclose(tr.a,10.) or not np.isclose(tr.e,-10.)):
                raise ValueError('Cache: se requiere raster metrico norte-arriba de 10 m.')
            sig = (ds.crs, tr, ds.width, ds.height)
            if signature is not None and sig != signature:
                raise ValueError('Cache: las referencias no comparten rejilla.')
            signature = sig
            e,n = Transformer.from_crs(4326,ds.crs,always_xy=True).transform(candidate['lon'],candidate['lat'])
            col,row = (~tr)*(e,n)
            center = np.array([col-.5,row-.5],float)
            if not np.isfinite(center).all() or not (0<=center[0]<ds.width and 0<=center[1]<ds.height):
                raise ValueError('Cache: centro candidato fuera de referencia.')
            diag = 1000*math.hypot(*nominal_km)*float(candidate['scale'])
            if not math.isfinite(diag) or diag<=0:
                raise ValueError('Cache: escala o huella invalida.')
            crops = []
            for factor in CROP_FACTORS:
                side=diag*factor
                size=max(1,round(side/tr.a))
                x,y,w,h=crop_window((ds.height,ds.width),center,side,tr.a)
                if w!=size or h!=size:
                    raise ValueError(f'Cache: recorte {factor:g} no cabe completo; no se reduce su tamano.')
                shift=(np.array([x+(w-1)/2,y+(h-1)/2])-center)*tr.a
                if np.max(np.abs(shift))>MAX_CACHE_SHIFT_AXIS_M:
                    raise ValueError(f'Cache: recorte {factor:g} requiere desplazar mas de 1 km por eje.')
                mask=ds.read_masks(1,window=Window(x,y,w,h))
                fraction=float(np.count_nonzero(mask)/mask.size)
                if fraction<MIN_CACHE_VALID_FRACTION:
                    raise ValueError(f'Cache: recorte {factor:g} tiene cobertura valida insuficiente ({fraction:.3f}).')
                crops.append(dict(crop_factor=factor,crop_window=[x,y,w,h],side_km=w*tr.a/1000,
                                  center_shift_col_row_m=shift.tolist(),valid_fraction=fraction))
                print(f'CACHE {name} | recorte {factor:g}: {w*tr.a/1000:.2f} km | '
                      f'desplazamiento col/fila {shift[0]:.1f}, {shift[1]:.1f} m | '
                      f'cobertura {100*fraction:.2f}%',flush=True)
            details.append(dict(reference=name,center_native_px=center.tolist(),crops=crops))
    return details


def geometry_check(H, source_shape, reference_shape, center, res, nominal_area):
    from iss_georef.lightglue_runtime import safe_homography
    if not safe_homography(H,source_shape):
        return None, 'singular_homography'
    h,w=source_shape; rh,rw=reference_shape
    corners=np.array([[-.5,-.5],[w-.5,-.5],[w-.5,h-.5],[-.5,h-.5]],float)
    p=cv2.perspectiveTransform(corners[:,None,:],H)[:,0,:]
    mid=cv2.perspectiveTransform(np.array([[[(w-1)/2,(h-1)/2]]],float),H)[0,0]
    if not np.isfinite(p).all() or not np.isfinite(mid).all():
        return None,'nonfinite_footprint'
    # Positive oriented area: a rotation of the image, not a mirror reflection.
    area=cv2.contourArea(p.astype(np.float32),oriented=True)
    if area<=0 or not cv2.isContourConvex(p.astype(np.float32)):
        return None,'invalid_footprint'
    ratio=float(area*res**2/nominal_area)
    distance=float(np.linalg.norm(mid-center)*res/1000)
    if not .45<=ratio<=2.5 or distance>15:
        return None,'outside_orbital_prior'
    rect=np.array([[-.5,-.5],[rw-.5,-.5],[rw-.5,rh-.5],[-.5,rh-.5]],np.float32)
    area_inside,_=cv2.intersectConvexConvex(p.astype(np.float32),rect)
    frac=float(np.clip(area_inside/area,0,1))
    if frac<.70:
        return None,'insufficient_reference_extent'
    return dict(footprint_area_ratio=ratio,center_distance_from_candidate_km=distance,
                footprint_inside_reference_fraction=frac,center_reference_px=mid.tolist()),'candidate'


def evaluate(p,q,scores,source_mask,reference_mask,center,res,nominal_area):
    from iss_georef.lightglue_runtime import inside_mask, hull
    from iss_georef.core import fit_xy
    p=np.asarray(p,float).reshape(-1,2); q=np.asarray(q,float).reshape(-1,2)
    scores=np.asarray(scores,float).reshape(-1)
    keep=inside_mask(p,source_mask)&inside_mask(q,reference_mask)&np.isfinite(scores)
    p,q,scores=p[keep],q[keep],scores[keep]
    seenp,seenq,ids=set(),set(),[]
    for i in np.argsort(-scores,kind='stable'):
        a=tuple(np.floor(p[i]+.5).astype(int)); b=tuple(np.floor(q[i]+.5).astype(int))
        if a in seenp or b in seenq: continue
        seenp.add(a);seenq.add(b);ids.append(i)
    p,q,scores=p[ids],q[ids],scores[ids]
    stats=dict(matches=len(p),inliers=0,coverage_iss=0.,coverage_ref=0.,status='no_consensus')
    if len(p)<MIN_INLIERS: return stats,None
    try: H,m=cv2.findHomography(p,q,cv2.RANSAC,THRESHOLD,maxIters=10000,confidence=.999)
    except cv2.error: return stats,None
    if H is None or m is None: return stats,None
    good=m.ravel().astype(bool)
    n=int(good.sum()); hs=hull(p[good],source_mask.shape); hr=hull(q[good],reference_mask.shape)
    stats.update(inliers=n,coverage_iss=hs,coverage_ref=hr)
    if n<MIN_INLIERS or hs<MIN_SOURCE_HULL or hr<MIN_REFERENCE_HULL: return stats,None
    try: H,_=fit_xy(p[good],q[good],'homography',robust=False)
    except (ValueError,cv2.error):return stats,None
    geo,status=geometry_check(H,source_mask.shape,reference_mask.shape,center,res,nominal_area)
    stats['status']=status
    if geo is None:return stats,None
    pred=cv2.perspectiveTransform(p[good,None,:],H)[:,0,:]
    rmse=float(np.sqrt(np.mean(np.sum((pred-q[good])**2,axis=1))))
    stats.update(geo,rmse_ref_px=rmse,rmse_m=rmse*res)
    if not math.isfinite(rmse) or rmse>THRESHOLD:
        stats['status']='excessive_fit_rmse';return stats,None
    return stats,(p,q,scores,good)


def search_reference(ref, src, features, source_work_shape, backend, candidate, nominal_km, limit, control, out):
    from iss_georef.lightglue_runtime import resize
    if ref.reference_zero_is_nodata or ref.crs is None or not ref.crs.is_projected or len(ref.data)!=1:
        raise ValueError('Referencia no compatible con INT002.')
    tr=ref.transform
    if abs(tr.b)>1e-10 or abs(tr.d)>1e-10 or tr.a<=0 or not np.isclose(tr.a,-tr.e):
        raise ValueError('Se requiere rejilla metrica norte-arriba, pixeles cuadrados.')
    res=float(tr.a)
    if not np.isclose(res,10.):raise ValueError('Esta prueba requiere referencia de 10 m.')
    center=ref.ll_to_pixel([[candidate['lon'],candidate['lat']]])[0]
    if not (0<=center[0]<ref.w and 0<=center[1]<ref.h):raise ValueError('Candidato fuera de referencia.')
    diag_m=1000*math.hypot(*nominal_km)*float(candidate['scale'])
    nominal_area=1e6*nominal_km[0]*nominal_km[1]*float(candidate['scale'])**2
    best=None; trials=[]
    for factor in CROP_FACTORS:
        x,y,w,h=crop_window(ref.mask.shape,center,diag_m*factor,res)
        mask=ref.mask[y:y+h,x:x+w]; band=ref.data[0,y:y+h,x:x+w]
        if not mask.any():continue
        vals=band[mask]
        if not np.isfinite(vals).all() or vals.min()<0 or vals.max()>1:raise ValueError('Referencia no normalizada.')
        b=np.clip(resize(np.where(mask,band,0).astype(np.float32),limit),0,1)**.55
        if b.max()<=b.min():continue
        f1=backend.extract(b)
        print(f'RECORTE {factor:g}: {w*res/1000:.2f} x {h*res/1000:.2f} km; trabajo {b.shape[1]} x {b.shape[0]} px',flush=True)
        for angle,f0,inv in features:
            p,q,c=backend.match(f0,f1)
            p=np.asarray(p,float).reshape(-1,2);q=np.asarray(q,float).reshape(-1,2)
            p=scale_points(p@inv[:,:2].T+inv[:,2],source_work_shape,src.mask.shape)
            q=scale_points(q,b.shape,(h,w))+np.array([x,y])
            stats,match=evaluate(p,q,c,src.mask,ref.mask,center,res,nominal_area)
            stats.update(angle_ccw_deg=angle,crop_factor=factor,crop_window=[x,y,w,h],reference_work_shape=list(b.shape))
            trials.append(stats)
            print(f'  Giro {angle:3d}: {stats["matches"]:4d} matches | {stats["inliers"]:4d} inliers | cobertura ISS {100*stats["coverage_iss"]:5.1f}% | {stats["status"]}',flush=True)
            if match is not None:
                key=(stats['inliers'],stats['coverage_iss'],-stats['rmse_ref_px'])
                if best is None or key>best[0]:best=(key,stats,match)
        del f1
    report=dict(method='superpoint_lightglue',search_version=VERSION,device=backend.device,max_keypoints=4096,
                threshold_native_reference_px=THRESHOLD,min_inliers=MIN_INLIERS,min_hull_fraction=MIN_SOURCE_HULL,
                min_reference_hull_fraction=MIN_REFERENCE_HULL,source_work_shape=list(source_work_shape),
                source_valid_fraction=float(src.mask.mean()),reference_valid_fraction=float(ref.mask.mean()),
                control_matches=control[0],control_median_work_px=control[1],trials=trials,
                candidate_rank=candidate['rank'],reference=ref.path,
                limitations='Nested crops centered where possible, shifted at reference edges; discrete orientations; exploratory geometry gates; no independent checks.')
    if best is None:
        write_json(out,report);return None,report
    _,stats,(p,q,c,good)=best
    report.update(selected_angle_ccw_deg=stats['angle_ccw_deg'],selected_trial=stats,reference_work_shape=stats['reference_work_shape'])
    write_json(out,report)
    return (p,q,c,good),report


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--ranking',type=Path,required=True)
    ap.add_argument('--geometry',type=Path,required=True)
    ap.add_argument('--photo',type=Path,required=True)
    ap.add_argument('--reference-dir',type=Path,required=True)
    ap.add_argument('--rank',type=int,default=1)
    ap.add_argument('--reuse-covering-cache',action='store_true',help='Admitir otra extension si todos los recortes caben con desplazamiento limitado y cobertura suficiente.')
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--max-size',type=int,default=1536)
    args=ap.parse_args()
    import iss_georef
    from iss_georef.core import Raster,Point,fit_points,export
    from iss_georef.lightglue_runtime import Backend,photo_preview,safe_homography
    from exportar_proyectiva_wgs84 import run as export_wgs84
    if iss_georef.__version__!='0.85.22+lightglue.int002' or Path(iss_georef.__file__).resolve().parent.parent.name!='iss-georef-desarrollo':
        raise ValueError('Ejecute desde desarrollo INT002, no desde el original.')
    ranking=json.loads(args.ranking.read_text());geometry=json.loads(args.geometry.read_text())
    candidate=next(c for c in ranking['candidates'] if c['rank']==args.rank)
    if digest(args.photo)!=ranking['photo_sha256'] or digest(args.geometry)!=ranking['geometry_sha256'] or args.photo.stem!=ranking['photo']:
        raise ValueError('Entradas no coinciden con el ranking orbital.')
    geom=geometry['photos'][ranking['photo']]
    nominal=geom['nadir_footprint_approx_km']
    manifest=json.loads((args.reference_dir/'manifest.json').read_text())
    config=manifest['configuration']
    exact_bbox=bool(np.allclose(config['bbox'],candidate['bbox_wsen'],rtol=0,atol=1e-9))
    if config['year']!=ranking['year'] or config['resolution_m']!=10 or config['threshold']!=20:
        raise ValueError('Referencia no corresponde al ano/resolucion/umbral.')
    if not exact_bbox and not args.reuse_covering_cache:
        raise ValueError('Extension distinta: requiere --reuse-covering-cache y control geometrico.')
    for name in ['OSM.tif','OSM_VIIRS.tif']:
        if digest(args.reference_dir/name)!=manifest['files_sha256'][name]:raise ValueError('SHA256 referencia invalido: '+name)
    cache_check=verify_cached_windows(args.reference_dir,candidate,nominal) if args.reuse_covering_cache else None
    args.out=args.out.resolve();args.out.mkdir(parents=True,exist_ok=False)
    write_json(args.out/'entrada.json',dict(version=VERSION,candidate=candidate,photo_sha256=ranking['photo_sha256'],
              geometry_sha256=ranking['geometry_sha256'],reference_manifest_sha256=digest(args.reference_dir/'manifest.json'),
              max_size=args.max_size,nominal_footprint_km=nominal,crop_factors=CROP_FACTORS,
              reference_dir=str(args.reference_dir.resolve()),reference_bbox=config['bbox'],exact_candidate_bbox=exact_bbox,
              cache_reuse_requested=args.reuse_covering_cache,cache_window_checks=cache_check,
              gates=dict(min_inliers=MIN_INLIERS,min_source_hull=MIN_SOURCE_HULL,min_reference_hull=MIN_REFERENCE_HULL,
                         max_center_distance_km=15,min_footprint_fraction_in_reference=.70,footprint_area_ratio=[.45,2.5])))
    print('Referencias locales verificadas. No se realizan descargas GEE/OSM.',flush=True)
    src=Raster(args.photo);a=photo_preview(src,args.max_size);backend=Backend('cuda')
    fzero=backend.extract(a);p,q,_=backend.match(fzero,fzero)
    med=float(np.median(np.linalg.norm(p-q,axis=1))) if len(p) else float('inf')
    if len(p)<30 or not math.isfinite(med) or med>1:raise ValueError('Control de auto-matching fallido.')
    print(f'Control ISS: {len(p)} matches, mediana {med:.4f} px',flush=True)
    control=(len(p),med)
    angles=sorted({0,90,180,270}|{(int(candidate['rotation_ccw_deg'])+d)%360 for d in range(-45,46,15)})
    features=[]
    for angle in angles:
        rot,inv=rotate_preview(a,angle)
        features.append((angle,fzero if angle==0 else backend.extract(rot),inv))
    chosen=None
    for name in ('OSM_VIIRS','OSM'):
        print('\nREFERENCIA:',name,flush=True)
        ref=Raster(args.reference_dir/(name+'.tif'),reference=True)
        result,report=search_reference(ref,src,features,a.shape,backend,candidate,nominal,args.max_size,control,args.out/(name+'_trials.json'))
        report.update(cache_reuse_requested=args.reuse_covering_cache,exact_candidate_bbox=exact_bbox,reference_bbox=config['bbox'],cache_window_checks=cache_check)
        write_json(args.out/(name+'_trials.json'),report)
        if result is not None:
            chosen=(name,ref,result,report);break
        del ref;gc.collect()
    if chosen is None:
        write_json(args.out/'resumen.json',dict(status='no_consensus',note='No se exporta georreferenciacion; no se amplian automaticamente los umbrales.'))
        print('SIN CONSENSO: no se exporta una solucion. RESULTADOS:',args.out,flush=True)
        return
    name,ref,(p,q,c,good),report=chosen
    ll=ref.pixel_to_ll(q)
    if not np.isfinite(ll).all():raise ValueError('Coordenadas GCP invalidas.')
    points=[Point(float(x),float(y),float(lon),float(lat),bool(g),'fit','superpoint_lightglue',float(s)) for (x,y),(lon,lat),g,s in zip(p,ll,good,c)]
    H=fit_points(points,ref,'homography')
    if not safe_homography(H,src.mask.shape):raise ValueError('Ajuste final invalido.')
    src.lightglue_report=report
    del features,fzero,backend;gc.collect()
    print('\nSELECCION:',json.dumps(report['selected_trial']),flush=True)
    fit=export(src,ref,points,args.out/'ajuste',model='homography',output_scale=1)
    summary={k:fit.get(k) for k in ('status','fit_count','fit_rmse_m','fit_hull_source_fraction','check_count','ncc','ssim','output_crs')}
    summary.update(reference=name,selected_trial=report['selected_trial'])
    write_json(args.out/'resumen.json',summary)
    print('AJUSTE:',json.dumps(summary,indent=2),flush=True)
    del src,ref,fit,chosen;gc.collect()
    export_wgs84(args.out/'ajuste',args.out/'georreferenciacion',25,17)
    print('RESULTADOS:',args.out,flush=True)


if __name__=='__main__':main()
