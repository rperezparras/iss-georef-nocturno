#!/usr/bin/env python3
"""INT007.1: coordinate the existing orbital ISS nighttime georeferencing modules.
No NASA target coordinates are used. A successful export remains needs_review.
"""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = 'INT007.3b-v1'
MODULES = ('calcular_huella_orbital.py', 'localizar_viirs_orbital.py',
           'generar_referencia_regional.py', 'localizar_lightglue_multiescala_v2.py',
           'exportar_proyectiva_wgs84.py', 'descargar_osm_madrid.py',
           'fusionar_osm_viirs_madrid.py', 'generar_referencia_regional_v2.py',
           'preparar_osm_pbf.py', 'generar_referencia_regional_v3.py', 'osm_pbf_cobertura.py')
DATASET = 'NOAA/VIIRS/DNB/MONTHLY_V1/VCMSLCFG'
URL = 'https://satchecker.cps.iau.org/tools/get-tles-around-epoch/'


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(obj, indent=2, allow_nan=False, ensure_ascii=False)+'\n', encoding='utf-8')
    tmp.replace(path)


def capture_time(photo, assume_utc=False, override=None):
    from PIL import Image, ExifTags
    with Image.open(photo) as im:
        if im.format != 'JPEG' or im.mode != 'RGB':
            raise ValueError('Esta version requiere el JPEG original RGB.')
        ex = im.getexif()
        raw = dict(ex)
        raw.update(ex.get_ifd(34665))
    d = {ExifTags.TAGS.get(k,k):v for k,v in raw.items()}
    if override is not None:
        dt = datetime.fromisoformat(override.replace('Z','+00:00'))
        if dt.tzinfo is None:
            raise ValueError('--capture-utc requiere zona horaria explicita.')
        return dt.astimezone(timezone.utc), {'source':'explicit_timestamp', 'original_exif':str(d.get('DateTimeOriginal',''))}
    dt = datetime.strptime(str(d['DateTimeOriginal']).strip(), '%Y:%m:%d %H:%M:%S')
    sub = str(d.get('SubsecTimeOriginal','')).strip()
    if sub:
        if not sub.isascii() or not sub.isdigit():
            raise ValueError('SubsecTimeOriginal invalido.')
        dt = dt.replace(microsecond=int((sub+'000000')[:6]))
    off = str(d.get('OffsetTimeOriginal','')).strip()
    if off:
        if not re.fullmatch(r'[+-]\d{2}:\d{2}',off):
            raise ValueError('OffsetTimeOriginal invalido.')
        dt = datetime.fromisoformat(dt.isoformat()+off)
        source = 'EXIF_with_offset'
    elif assume_utc:
        dt = dt.replace(tzinfo=timezone.utc)
        source = 'EXIF_assumed_UTC'
    else:
        raise ValueError('EXIF sin zona horaria. Verifique la hora y use --assume-utc o --capture-utc.')
    return dt.astimezone(timezone.utc), {'source':source, 'original_exif':str(d['DateTimeOriginal']), 'subseconds':sub,'offset':off or None}


def tle_checksum(line):
    return (len(line)==69 and line[-1].isdigit() and
            sum(int(c) if c.isdigit() else 1 if c=='-' else 0 for c in line[:-1])%10==int(line[-1]))


def tle_epoch(line):
    yy=int(line[18:20]); year=1900+yy if yy>=57 else 2000+yy
    day=float(line[20:32]); jan=datetime(year,1,1,tzinfo=timezone.utc)
    if not 1<=day<1+(datetime(year+1,1,1,tzinfo=timezone.utc)-jan).days:
        raise ValueError('Epoca TLE invalida.')
    return jan+timedelta(days=day-1)


def tle_records(payload):
    if not isinstance(payload,list):
        raise ValueError('Respuesta SatChecker inesperada.')
    return [(str(row['tle_line1']).strip(), str(row['tle_line2']).strip())
            for group in payload for row in group['orbital_data']]


def select_tle(records, dt):
    rows=[]
    for l1,l2 in set(records):
        if not (l1.startswith('1 25544') and l2.startswith('2 25544') and tle_checksum(l1) and tle_checksum(l2)):
            continue
        epoch=tle_epoch(l1); hours=abs((dt-epoch).total_seconds())/3600
        if hours<=48:
            rows.append((hours,epoch,l1,l2))
    return min(rows) if rows else None


def get_tle(cache, name, dt, cache_only):
    cache.mkdir(parents=True,exist_ok=True)
    key=hashlib.sha256(dt.isoformat().encode()).hexdigest()[:16]
    timed=cache/f'25544_{key}_historico.json'
    records=[]; sources=[]
    for p in (timed,cache/f'{name}_historico.json'):
        if p.is_file():
            records.extend(tle_records(read_json(p))); sources.append(str(p))
    p=cache/f'{name}.tle'
    if p.is_file():
        lines=p.read_text().splitlines()
        l1=next((s.strip() for s in lines if s.startswith('1 25544')),None)
        l2=next((s.strip() for s in lines if s.startswith('2 25544')),None)
        if l1 and l2: records.append((l1,l2)); sources.append(str(p))
    chosen=select_tle(records,dt)
    if chosen is None:
        if cache_only:
            raise RuntimeError('No hay TLE valido en cache a menos de 48 horas de la captura.')
        import requests
        response=requests.get(URL,params={'id':25544,'id_type':'catalog','epoch':dt.timestamp()/86400+2440587.5,'count_before':2,'count_after':2},timeout=60)
        response.raise_for_status(); payload=response.json()
        chosen=select_tle(tle_records(payload),dt)
        if chosen is None: raise RuntimeError('SatChecker no devolvio TLE valido dentro de 48 horas.')
        if timed.exists(): raise RuntimeError('Cache TLE existente incompatible; no se sobrescribe.')
        write_json(timed,payload); sources=[str(timed)]
    hours,epoch,l1,l2=chosen
    return l1,l2,{'source_files':sources,'epoch_utc':epoch.isoformat(),'absolute_age_hours':hours,'norad':25544}


def orbital_position(dt,l1,l2):
    from skyfield.api import EarthSatellite,load,wgs84
    from skyfield.framelib import itrs
    import numpy as np
    ts=load.timescale(builtin=True); sat=EarthSatellite(l1,l2,'ISS',ts)
    pos=sat.at(ts.from_datetime(dt))
    if pos.message: raise RuntimeError(str(pos.message))
    geo=wgs84.geographic_position_of(pos)
    ecef=pos.frame_xyz(itrs).m
    if not np.isfinite(ecef).all() or not 100<float(geo.elevation.km)<1000:
        raise ValueError('Posicion orbital no plausible para ISS.')
    return dict(capture_utc=dt.isoformat(),tle_epoch_utc=sat.epoch.utc_datetime().isoformat(),
                longitude_deg=float(geo.longitude.degrees),latitude_deg=float(geo.latitude.degrees),
                altitude_km=float(geo.elevation.km),ecef_m=ecef.tolist())


def verify_files(folder, manifest, required):
    for n in required:
        if digest(folder/n)!=manifest['files_sha256'][n]:
            raise ValueError('SHA256 no coincide: '+str(folder/n))


def find_viirs(cache,geom,project):
    from rasterio.warp import transform_bounds
    import rasterio
    bbox=geom['image_envelope_bbox_wsen']; year=int(geom['capture_utc'][:4])
    spec=dict(dataset=DATASET,bbox=bbox,year=year,project=project,aggregation='INT004 annual cf_cvg weighted native grid')
    key=hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()[:20]
    paths=sorted(cache.glob('*/manifest.json'),key=lambda p:(p.parent.name!=key,p.parent.name))
    for p in paths:
        try:
            m=read_json(p); c=m['configuration']
            if any(c.get(k)!=v for k,v in spec.items() if k!='bbox'): continue
            folder=p.parent
            verify_files(folder,m,('VIIRS.tif','VIIRS_observaciones.tif'))
            with rasterio.open(folder/'VIIRS.tif') as ds:
                w,s,e,n=transform_bounds(ds.crs,'EPSG:4326',*ds.bounds,densify_pts=41)
            if w<=bbox[0]+1e-8 and s<=bbox[1]+1e-8 and e>=bbox[2]-1e-8 and n>=bbox[3]-1e-8:
                from generar_referencia_regional import read_viirs
                read_viirs(folder,bbox)
                return folder/'VIIRS.tif'
        except (ValueError,KeyError,OSError) as exc:
            print('CACHE VIIRS descartada:',p.parent.name,str(exc),flush=True)
    return None


def find_references(cache,candidate,geom,year,provider='auto'):
    from localizar_lightglue_multiescala_v2 import verify_cached_windows
    from descargar_osm_madrid import ROADS
    import rasterio
    from pyproj import Transformer
    import numpy as np
    nominal=geom['nadir_footprint_approx_km']; found=[]
    for p in sorted(cache.glob('*/manifest.json')):
        try:
            m=read_json(p); c=m['configuration']
            if (c.get('year')!=year or c.get('resolution_m')!=10 or c.get('threshold')!=20 or
                c.get('dataset')!=DATASET or c.get('highway_classes')!=ROADS): continue
            folder=p.parent
            with rasterio.open(folder/'OSM_VIIRS.tif') as ds:
                x,y=Transformer.from_crs(4326,ds.crs,always_xy=True).transform(candidate['lon'],candidate['lat'])
                if not(ds.bounds.left<=x<=ds.bounds.right and ds.bounds.bottom<=y<=ds.bounds.top): continue
            verify_files(folder,m,('OSM.tif','OSM_VIIRS.tif','OSM.json'))
            provenance=read_json(folder/'OSM.json')
            is_pbf=(provenance.get('source')=='Geofabrik PBF via ogr2ogr/GeoPackage' and
                    bool(re.fullmatch(r'[0-9a-f]{64}',str(provenance.get('pbf_sha256','')))))
            if provenance.get('source')=='Geofabrik PBF mosaic via ogr2ogr/GeoPackage':
                sources=provenance.get('pbf_sources',[])
                is_pbf=(provenance.get('coverage_complete') is True and len(sources)>=2 and
                        all(re.fullmatch(r'[0-9a-f]{64}',str(s.get(k,'')))
                            for s in sources for k in ('pbf_sha256','boundary_sha256','index_manifest_sha256')))
            is_overpass=c.get('osm_mode')=='Overpass'
            if provider=='pbf' and not is_pbf: continue
            if provider=='overpass' and not is_overpass: continue
            checks=verify_cached_windows(folder,candidate,nominal)
            exact=bool(np.allclose(c['bbox'],candidate['bbox_wsen'],rtol=0,atol=1e-9))
            shift=max(abs(s) for check in checks for crop in check['crops'] for s in crop['center_shift_col_row_m'])
            valid=min(crop['valid_fraction'] for check in checks for crop in check['crops'])
            found.append(((not is_pbf,not exact,shift,-valid,folder.name),folder,checks))
        except (ValueError,KeyError,OSError) as exc:
            print('CACHE REGIONAL descartada:',p.parent.name,str(exc),flush=True)
    return sorted(found,key=lambda r:r[0])


class NoPBFCoverage(Exception):
    pass


def run_module(script,args,root,env,logfile):
    cmd=[sys.executable,'-u',str(script),*map(str,args)]
    start=time.monotonic(); last_result=None
    print('\nMODULO:',script.name,flush=True)
    with logfile.open('w',encoding='utf-8') as log:
        log.write(json.dumps(cmd)+'\n'); log.flush()
        with subprocess.Popen(cmd,cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1) as proc:
            for line in proc.stdout:
                log.write(line); log.flush()
                if len(line)<500: print(line,end='',flush=True)
                if line.startswith('RESULTADOS:'): last_result=line.split(':',1)[1].strip()
            rc=proc.wait()
        log.write(f'\nexit={rc}; elapsed_s={time.monotonic()-start:.3f}\n')
    if rc==3 and script.name=='generar_referencia_regional_v3.py':
        raise NoPBFCoverage('No hay extracto PBF que cubra la rejilla: '+str(logfile))
    if rc!=0: raise RuntimeError(f'{script.name} fallo (codigo {rc}); log: {logfile}')
    return (root/last_result).resolve() if last_result else None


def check_output(folder):
    """Exit 0 from the matcher can mean no consensus. Verify actual products."""
    summary=read_json(folder/'resumen.json')
    if summary['status']=='no_consensus':
        if (folder/'georreferenciacion/registered_WGS84.tif').exists():
            raise RuntimeError('Salida incompatible con no_consensus.')
        return None
    if summary['status']!='needs_review' or summary['fit_count']<30:
        raise RuntimeError('Estado de ajuste no reconocido.')
    r=read_json(folder/'georreferenciacion/report_INT003.json')
    tif=folder/'georreferenciacion/registered_WGS84.tif'
    import rasterio
    import numpy as np
    with rasterio.open(tif) as ds:
        if (ds.crs.to_epsg()!=4326 or ds.count!=3 or ds.dtypes!=('uint8',)*3 or
            ds.nodata is not None or not np.count_nonzero(ds.dataset_mask())):
            raise RuntimeError('GeoTIFF final no valido.')
    if (r['status']!='needs_review' or r['observed_fit_count']!=summary['fit_count'] or
        r['independent_validation'] or r['raster']['rgb_samples_verified']<=0):
        raise RuntimeError('Informe de exportacion inconsistente.')
    for name in ('rejilla_derivada_NO_VALIDADA.points','observados_control.points'):
        if not (tif.parent/name).is_file(): raise RuntimeError('Faltan GCP: '+name)
    return dict(geotiff=str(tif),sha256=digest(tif),fit=summary,grid=r['grid'],raster=r['raster'])


def process(a,out,state):
    from calcular_huella_orbital import camera,solve
    from importlib.metadata import version
    root=a.root.resolve(); scripts=Path(__file__).resolve().parent
    dev=root/'programas/iss-georef-desarrollo'
    if scripts!=root/'scripts': raise ValueError('Copie el coordinador a la carpeta scripts del proyecto.')
    env=os.environ.copy(); env['PYTHONPATH']=str(dev)
    import iss_georef
    if iss_georef.__version__!='0.85.22+lightglue.int002' or Path(iss_georef.__file__).resolve().parent.parent!=dev.resolve():
        raise ValueError('PYTHONPATH debe apuntar a la copia de desarrollo INT002.')
    photo=a.photo.resolve(strict=True); name=photo.stem
    dt,clock=capture_time(photo,a.assume_utc,a.capture_utc)
    if not 2013<=dt.year<datetime.now(timezone.utc).year:
        raise ValueError('Esta version requiere un ano VIIRS completo desde 2013.')
    cam=camera(photo)
    state.update(photo=str(photo),photo_sha256=digest(photo),capture_utc=dt.isoformat(),clock=clock,camera=cam,
                 parameters=dict(max_tilt=a.max_tilt,viirs_resolution_m=500,scales=[1,1.1,1.25,1.4],angle_step=15,
                                 max_candidates=a.max_candidates,max_new_references=a.max_new_references,cache_only=a.cache_only,
                                 reference_resolution_m=10,threshold=20,max_size=1536,gee_project=a.gee_project,osm_provider=a.osm_provider),
                 versions={x:version(x) for x in ('skyfield','sgp4','numpy','rasterio','torch')},
                 modules_sha256={x:digest(scripts/x) for x in MODULES},coordinator_sha256=digest(__file__))
    write_json(out/'pipeline.json',state)
    # Keep an original-path alias only when the legacy search module needs .JPG.
    if photo.suffix=='.JPG': photos_dir=photo.parent
    else:
        photos_dir=out/'entrada'; photos_dir.mkdir(); (photos_dir/(name+'.JPG')).symlink_to(photo)
    l1,l2,tle=get_tle(root/'datos/orbitas/ISS_25544',name,dt,a.cache_only)
    (out/'ISS_25544.tle').write_text(f'ISS (ZARYA)\n{l1}\n{l2}\n')
    pos=orbital_position(dt,l1,l2); state['tle']=tle; state['orbit']=pos
    write_json(out/'posicion_orbital.json',{'method':'SGP4 / ITRS / WGS84','photos':{name:pos}})
    geom,features,_=solve(name,pos,cam,a.max_tilt)
    geometry=out/'geometria_orbital.json'
    write_json(geometry,{'photos':{name:geom},'limitations':['WGS84 zero height; no DEM','Unknown camera attitude; tilt bound is a hypothesis','No orbit/time uncertainty buffer']})
    write_json(out/'regiones_busqueda.geojson',{'type':'FeatureCollection','features':features})
    print('ORBITA Y GEOMETRIA:',json.dumps(geom),flush=True)
    state['stage']='viirs_search'; write_json(out/'pipeline.json',state)
    viirs_cache=root/'datos/viirs_busqueda'; viirs=find_viirs(viirs_cache,geom,a.gee_project)
    if viirs is None and a.cache_only: raise RuntimeError('No hay VIIRS de busqueda verificado que cubra la envolvente.')
    search=out/'localizacion_viirs'
    cmd=['--geometry',geometry,'--photos-dir',photos_dir,'--photo',name,'--res',500,'--angle-step',15,
         '--scales',1,1.1,1.25,1.4,'--top',20,'--separation-km',15,'--gee-project',a.gee_project,'--cache',viirs_cache,'--out',search]
    if viirs is not None: cmd+=['--viirs-local',viirs]; print('CACHE VIIRS reutilizada:',viirs,flush=True)
    run_module(scripts/'localizar_viirs_orbital.py',cmd,root,env,out/'viirs.log')
    rankpath=search/'candidatos.json'; ranking=read_json(rankpath)
    if ranking['photo_sha256']!=state['photo_sha256'] or ranking['geometry_sha256']!=digest(geometry) or ranking['year']!=dt.year:
        raise RuntimeError('Ranking no corresponde a las entradas actuales.')
    state.update(stage='detailed_search',ranking=str(rankpath),viirs_reference=ranking['viirs_path'],attempts=[])
    write_json(out/'pipeline.json',state)
    cache=root/'datos/referencias_regionales'; new=0
    for candidate in sorted(ranking['candidates'],key=lambda c:c['rank'])[:a.max_candidates]:
        rank=candidate['rank']; attempt=out/f'candidato_{rank:02d}'; attempt.mkdir()
        record={'candidate':candidate,'status':'selecting_reference'}; state['attempts'].append(record)
        write_json(out/'pipeline.json',state)
        refs=find_references(cache,candidate,geom,dt.year,a.osm_provider)
        if refs:
            ref=refs[0][1]; record['reference_mode']='covering_cache'
        elif a.cache_only or new>=a.max_new_references:
            record['status']='no_covering_reference_within_budget'; write_json(out/'pipeline.json',state); continue
        else:
            new+=1
            try:
                ref=run_module(scripts/'generar_referencia_regional_v3.py',[
                    '--bbox',*candidate['bbox_wsen'],'--year',dt.year,'--res',10,'--umbral',20,
                    '--gee-project',a.gee_project,'--cache',cache,'--osm-provider',a.osm_provider],root,env,attempt/'referencia.log')
            except NoPBFCoverage as exc:
                record.update(status='no_covering_pbf',reason=str(exc)); write_json(out/'pipeline.json',state); continue
            if ref is None or not (ref/'manifest.json').is_file(): raise RuntimeError('Generador no devolvio referencia.')
            record['reference_mode']='generated_or_exact_cache'
            from localizar_lightglue_multiescala_v2 import verify_cached_windows
            try: verify_cached_windows(ref,candidate,geom['nadir_footprint_approx_km'])
            except ValueError as exc:
                record.update(status='reference_geometry_rejected',reason=str(exc)); write_json(out/'pipeline.json',state); continue
        record.update(reference_dir=str(ref),reference_manifest_sha256=digest(ref/'manifest.json'),
                      osm_provenance=read_json(ref/'OSM.json'),status='matching')
        write_json(out/'pipeline.json',state)
        detail=attempt/'matching'
        run_module(scripts/'localizar_lightglue_multiescala_v2.py',[
            '--ranking',rankpath,'--geometry',geometry,'--photo',photo,'--reference-dir',ref,
            '--reuse-covering-cache','--rank',rank,'--max-size',1536,'--out',detail],root,env,attempt/'matching.log')
        product=check_output(detail)
        if product is None:
            record['status']='no_consensus'; write_json(out/'pipeline.json',state); continue
        record['status']='needs_review'
        state.update(status='needs_review',stage='complete',selected_rank=rank,product=product,completed_utc=utc())
        write_json(out/'pipeline.json',state)
        print('\nGEOTIFF WGS84:',product['geotiff'],flush=True)
        print('ESTADO: needs_review; sin validacion geografica independiente.',flush=True)
        return 0
    state.update(status='no_accepted_solution',stage='complete',completed_utc=utc())
    write_json(out/'pipeline.json',state)
    print('SIN SOLUCION dentro de los candidatos y presupuesto examinados.',flush=True)
    return 2


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('photo',type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'ISS_GeoRef_Proyecto')
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--assume-utc',action='store_true',help='Accept EXIF time without offset as UTC, after verification.')
    p.add_argument('--capture-utc',help='Explicit capture timestamp with timezone, overrides EXIF time.')
    p.add_argument('--cache-only',action='store_true',help='No geographic downloads (TLE, GEE, OSM).')
    p.add_argument('--max-candidates',type=int,default=3)
    p.add_argument('--max-new-references',type=int,default=1)
    p.add_argument('--max-tilt',type=float,default=30)
    p.add_argument('--gee-project',default='iss-georef-research-rpz')
    p.add_argument('--osm-provider',choices=('auto','pbf','overpass'),default='auto',help='auto: prefer PBF cache/local, allow Overpass fallback; pbf: never Overpass; overpass: only Overpass.')
    a=p.parse_args()
    if not (1<=a.max_candidates<=20 and 0<=a.max_new_references<=a.max_candidates and math.isfinite(a.max_tilt) and 0<a.max_tilt<60):
        p.error('Limites invalidos de candidatos/descargas/inclinacion.')
    out=a.out.resolve(); out.mkdir(parents=True,exist_ok=False)
    state=dict(version=VERSION,status='running',stage='metadata_orbit',started_utc=utc(),
               selection_policy='First geometrically accepted candidate in descending VIIRS rank; not a global optimum.',
               limitations=['No NASA target coordinates used.','No independent geographical accuracy demonstrated by this run.',
                            'Regional UTM 10 m reference, existing raster size limits, VIIRS full years, no antimeridian or polar regions.',
                            'OSM current or cached, not necessarily contemporary to capture.','First accepted hypothesis; false positives remain possible.'])
    write_json(out/'pipeline.json',state)
    started=time.monotonic()
    try:
        rc=process(a,out,state)
    except Exception as exc:
        state.update(status='technical_error',error_type=type(exc).__name__,error=str(exc),completed_utc=utc())
        rc=1; print('ERROR:',str(exc),file=sys.stderr,flush=True)
    except KeyboardInterrupt:
        state.update(status='interrupted',completed_utc=utc()); rc=130
    state['elapsed_s']=time.monotonic()-started
    write_json(out/'pipeline.json',state)
    print('RESULTADOS:',out,flush=True)
    return rc


if __name__=='__main__':
    sys.exit(main())
