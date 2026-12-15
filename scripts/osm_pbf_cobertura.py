#!/usr/bin/env python3
"""INT007.3b: complete a requested grid with verified Geofabrik extracts.
No missing areas are rasterized as empty roads. Downloads are a separate,
explicit provisioning step; the reference generator itself only reads local PBFs.
"""
import argparse
import hashlib
import json
from pathlib import Path
import math
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import numpy as np
import requests
from pyproj import Transformer
from shapely import segmentize
from shapely.geometry import box, shape, GeometryCollection
from shapely.ops import transform as transform_geom, unary_union

from generar_referencia_regional import ROADS, ATTRIBUTION, grid_for, sha256, write_json, write_raster, utc
from generar_referencia_regional_v2 import verify_source, prepare_raster, exact_viirs, NoPBFCoverage
from preparar_osm_pbf import boundary_geometry, prepare_index, raster_from_index

VERSION = 'INT007.3b-v1'
CATALOG_URL = 'https://download.geofabrik.de/index-v1.json'
MOSAIC_SOURCE = 'Geofabrik PBF mosaic via ogr2ogr/GeoPackage'


def required_geographic(crs, bounds):
    return transform_geom(Transformer.from_crs(crs,4326,always_xy=True).transform,
                          segmentize(box(*bounds).buffer(250),1000))


def local_extracts(catalog, geographic):
    result = []
    for pbf in sorted(catalog.rglob('*-latest.osm.pbf'), key=lambda p:(p.stat().st_size,str(p))):
        boundary = pbf.with_name(pbf.name.removesuffix('-latest.osm.pbf')+'.geojson')
        if not boundary.is_file():
            print('PBF omitido: falta poligono',pbf,flush=True)
            continue
        geom = boundary_geometry(boundary)
        if geom.intersection(geographic).area > 0:
            # Verification is deferred until an extract is selected.
            result.append(dict(pbf=pbf.resolve(),boundary=boundary.resolve(),geom=geom))
    return result


def cover_subset(geographic, entries):
    """Prefer one complete extract; otherwise choose by marginal area coverage.
    Exact union coverage is always required; area fractions are diagnostic only.
    Entries are in deterministic preference order (small files first for local).
    """
    for entry in entries:
        if entry['geom'].covers(geographic):
            return [entry], GeometryCollection()
    covered = GeometryCollection()
    remaining = geographic
    chosen = []
    available = list(entries)
    while available:
        if covered.covers(geographic):
            return chosen, GeometryCollection()
        gains = [remaining.intersection(e['geom']).area for e in available]
        i = max(range(len(gains)),key=gains.__getitem__)
        if gains[i] <= 0:
            break
        item = available.pop(i)
        chosen.append(item)
        covered = unary_union([covered,item['geom']])
        remaining = geographic.difference(covered)
    return chosen, remaining


def choose_local(catalog, geographic):
    entries = local_extracts(catalog, geographic)
    chosen, missing = cover_subset(geographic, entries)
    if not chosen or not unary_union([e['geom'] for e in chosen]).covers(geographic):
        fraction = 1-missing.area/geographic.area
        raise NoPBFCoverage(f'Cobertura PBF local conjunta: {100*fraction:.5f}%; se exige el 100% de la rejilla y margen 250 m.')
    for e in chosen:
        verify_source(e['pbf'],e['boundary'])
    return chosen


def prepare_local_raster(catalog, crs, tr, w, h, bounds):
    geographic = required_geographic(crs,bounds)
    selected = choose_local(catalog,geographic)
    if len(selected)==1:
        e=selected[0]
        print('PROVEEDOR OSM: Geofabrik PBF',e['pbf'],flush=True)
        return prepare_raster(e['pbf'],e['boundary'],geographic,crs,tr,w,h,bounds)
    print('PROVEEDOR OSM: mosaico PBF, cobertura conjunta completa',flush=True)
    sources=[]
    for e in sorted(selected,key=lambda e:str(e['pbf'])):
        print('  EXTRACTO:',e['pbf'],flush=True)
        db,spec=prepare_index(e['pbf'],e['boundary'])
        sources.append(dict(pbf=str(e['pbf']),boundary=str(e['boundary']),
                      pbf_sha256=spec['pbf_sha256'],boundary_sha256=spec['boundary_sha256'],
                      index=str(db),index_manifest_sha256=sha256(db.parent/'manifest.json')))
    spec=dict(version=VERSION,sources=sources,highway_classes=ROADS,crs=crs.to_string(),
              transform=list(tr)[:6],width=w,height=h,bounds=list(bounds),
              rasterization='all_touched centerlines; binary OR of complete ways',coverage_margin_m=250)
    key=hashlib.sha256(json.dumps(spec,sort_keys=True,allow_nan=False).encode()).hexdigest()[:20]
    parent=catalog/'mosaicos'; parent.mkdir(parents=True,exist_ok=True)
    target=parent/key
    if target.exists():
        meta=json.loads((target/'manifest.json').read_text())
        if meta['configuration']!=spec or any(sha256(target/name)!=meta['files_sha256'][name] for name in ('OSM.tif','OSM.json')):
            raise ValueError('Cache raster mosaico PBF inconsistente: '+str(target))
        print('CACHE MOSAICO PBF VERIFICADA:',target,flush=True)
        return target/'OSM.tif'
    start=time.perf_counter()
    pixels=np.zeros((h,w),dtype=np.uint8)
    counts=[]
    for source in sources:
        try:
            roads, part, seconds = raster_from_index(Path(source['index']),geographic,crs,tr,w,h,bounds)
        except ValueError as exc:
            if str(exc)!='No hay vias seleccionadas en la rejilla.': raise
            counts.append(0)
            continue
        np.bitwise_or(pixels,part,out=pixels)
        counts.append(len(roads))
        print(f'  {Path(source["pbf"]).name}: {len(roads)} vias; {seconds:.2f} s',flush=True)
    if not pixels.any():
        raise ValueError('Mosaico OSM sin vias seleccionadas.')
    with tempfile.TemporaryDirectory(dir=parent,prefix='.pbf_mosaic_') as tmp:
        stage=Path(tmp)/'data';stage.mkdir()
        write_raster(stage/'OSM.tif',pixels,crs,tr,None,'OSM binary road presence',
                     dict(source=ATTRIBUTION,provider=MOSAIC_SOURCE,mosaic_key=key,rasterization='all_touched centerlines; binary OR'))
        write_json(stage/'OSM.json',dict(source=MOSAIC_SOURCE,attribution=ATTRIBUTION,
                     pbf_sources=sources,mosaic_key=key,coverage_margin_m=250,coverage_complete=True,
                     highway_classes=ROADS,linear_geometries_per_extract=counts,road_pixels=int(pixels.sum()),
                     crs=crs.to_string(),transform=list(tr)[:6],bounds=list(bounds),width=w,height=h,pixel_size_m=abs(tr.a),
                     extraction_rasterization_seconds=time.perf_counter()-start,
                     limitations='Contemporary OSM snapshots may differ in date. GDAL lines layer; no relation-only roads. Overlapping binary road pixels combined by OR; vector counts may include duplicates.'))
        write_json(stage/'manifest.json',dict(configuration=spec,created_utc=utc(),
                   files_sha256={n:sha256(stage/n) for n in ('OSM.tif','OSM.json')}))
        stage.rename(target)
    print(f'MOSAICO PBF: {int(pixels.sum())} pixeles | {time.perf_counter()-start:.2f} s',flush=True)
    return target/'OSM.tif'


def get(url):
    response=requests.get(url,timeout=(30,120));response.raise_for_status();return response


def geofabrik_url(url):
    u=urlsplit(url)
    if u.scheme!='https' or u.netloc!='download.geofabrik.de' or u.query or u.fragment or '..' in u.path.split('/'):
        raise ValueError('URL Geofabrik inesperada: '+url)
    return url


def provision(entry,catalog):
    url=entry['url'];name=Path(urlsplit(url).path).name
    if not re.fullmatch(r'[a-z0-9-]+-latest\.osm\.pbf',name):
        raise ValueError('Nombre PBF inesperado: '+name)
    slug=name.removesuffix('-latest.osm.pbf')
    target=catalog/slug
    if target.exists():
        raise ValueError('Carpeta PBF existente sin par verificado; no se sobrescribe: '+str(target))
    with tempfile.TemporaryDirectory(dir=catalog,prefix='.download_pbf_') as tmp:
        stage=Path(tmp)/'data';stage.mkdir()
        pbf=stage/name; checksum=stage/(name+'.md5'); boundary=stage/(slug+'.geojson')
        boundary.write_bytes(entry['boundary_bytes'])
        print('DESCARGANDO EXTRACTO ADICIONAL:',url,flush=True)
        subprocess.run(['curl','-fL','--retry','3','--connect-timeout','30',url,'-o',str(pbf)],check=True)
        checksum.write_bytes(get(geofabrik_url(url+'.md5')).content)
        m=re.fullmatch(r'([a-fA-F0-9]{32})\s+\*?([^\s]+)\s*',checksum.read_text())
        if not m or m.group(2)!=name: raise ValueError('MD5 de Geofabrik inesperado.')
        with pbf.open('rb') as f: actual=hashlib.file_digest(f,'md5').hexdigest()
        if actual!=m.group(1).lower(): raise ValueError('MD5 incorrecto (posible cambio de instantanea); no se instala el extracto.')
        (stage/'SHA256SUMS').write_text(''.join(f'{sha256(p)}  {p.name}\n' for p in (pbf,boundary)))
        verify_source(pbf,boundary)
        stage.rename(target)
    print('EXTRACTO VERIFICADO:',target,flush=True)


def plan_missing(geographic, local, remote, max_extra):
    covered=unary_union([e['geom'] for e in local]) if local else GeometryCollection()
    remaining=geographic.difference(covered)
    if covered.covers(geographic): return []
    chosen=[]; candidates=list(remote)
    while candidates and len(chosen)<max_extra:
        gains=[remaining.intersection(e['geom']).area for e in candidates]
        i=max(range(len(gains)),key=gains.__getitem__)
        if gains[i]<=0: break
        e=candidates.pop(i);chosen.append(e)
        covered=unary_union([covered,e['geom']])
        if covered.covers(geographic): return chosen
        remaining=geographic.difference(covered)
    raise NoPBFCoverage('Los extractos adicionales disponibles no cubren la rejilla completa dentro del presupuesto. No se descargan PBF.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ranking',type=Path,required=True)
    p.add_argument('--rank',type=int,default=1)
    p.add_argument('--root',type=Path,default=Path.home()/'ISS_GeoRef_Proyecto')
    p.add_argument('--parent',required=True,help='Geofabrik parent ID for provisioning, e.g. france. Not a search prior.')
    p.add_argument('--max-extra',type=int,default=3)
    p.add_argument('--gee-project',default='iss-georef-research-rpz')
    a=p.parse_args()
    if not 0<=a.max_extra<=10: p.error('Presupuesto de extractos invalido.')
    data=json.loads(a.ranking.read_text());c=next(c for c in data['candidates'] if c['rank']==a.rank)
    bbox=c['bbox_wsen'];year=data['year'];lon=c['lon'];lat=c['lat']
    from rasterio.crs import CRS
    # Same UTM selection as INT004 (bbox midpoint).
    zone=min(60,max(1,int(math.floor(((bbox[0]+bbox[2])/2+180)/6))+1))
    crs=CRS.from_epsg((32600 if (bbox[1]+bbox[3])/2>=0 else 32700)+zone)
    root=a.root.resolve();catalog=root/'datos/OSM_PBF';catalog.mkdir(parents=True,exist_ok=True)
    # All examined regional VIIRS grids already exist from the preceding failed run.
    # Require the exact cache: never download VIIRS during this provisioning step.
    from localizar_viirs_orbital import DATASET,viirs_cache
    spec=dict(dataset=DATASET,bbox=bbox,year=year,project=a.gee_project,
              aggregation='INT004 annual cf_cvg weighted native grid')
    key=hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()[:20]
    cache=root/'datos/viirs_regional'
    if not (cache/key/'manifest.json').is_file():
        raise FileNotFoundError('Falta la cache VIIRS regional del candidato: '+str(cache/key))
    viirs=exact_viirs(viirs_cache(cache,bbox,year,a.gee_project),bbox,year)
    tr,w,h,bounds=grid_for(viirs,crs,10)
    geographic=required_geographic(crs,bounds)
    local=local_extracts(catalog,geographic)
    for e in local: verify_source(e['pbf'],e['boundary'])
    covered=unary_union([e['geom'] for e in local]) if local else GeometryCollection()
    missing=geographic.difference(covered)
    print(f'CANDIDATO {a.rank}: {lon:.5f}, {lat:.5f}; rejilla {w} x {h}, {crs}',flush=True)
    print(f'COBERTURA LOCAL INICIAL: {100*(1-missing.area/geographic.area):.5f}% (diagnostico en coordenadas geograficas)',flush=True)
    if covered.covers(geographic):
        print('COBERTURA COMPLETA: no se necesitan nuevos PBF.',flush=True);return
    index=get(CATALOG_URL).json()
    remote=[]
    installed={e['pbf'].name for e in local}
    for f in index['features']:
        props=f['properties']
        if props.get('parent')!=a.parent or not props.get('urls',{}).get('pbf'):continue
        url=geofabrik_url(props['urls']['pbf']);name=Path(urlsplit(url).path).name
        if name in installed or not re.fullmatch(r'[a-z0-9-]+-latest\.osm\.pbf',name):continue
        if shape(f['geometry']).intersection(missing).area<=0:continue
        raw=get(geofabrik_url(url.removesuffix('-latest.osm.pbf')+'.geojson')).content
        # Use the actual boundary file, not just the index approximation.
        with tempfile.TemporaryDirectory() as tmp:
            bp=Path(tmp)/'boundary.geojson';bp.write_bytes(raw);geom=boundary_geometry(bp)
        if geom.intersection(missing).area>0:
            remote.append(dict(url=url,geom=geom,boundary_bytes=raw))
    selected=plan_missing(geographic,local,sorted(remote,key=lambda e:e['url']),a.max_extra)
    print('PLAN DE EXTRACTOS:',*[e['url'] for e in selected],sep='\n  ',flush=True)
    for e in selected:provision(e,catalog)
    chosen=choose_local(catalog,geographic)
    print('COBERTURA CONJUNTA VERIFICADA: 100% |',len(chosen),'extractos',flush=True)


if __name__=='__main__':main()
