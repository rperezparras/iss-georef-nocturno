#!/usr/bin/env python3
"""INT007.2c: local Geofabrik provider, preserving INT004 fusion and cache format."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

from generar_referencia_regional import (
    ATTRIBUTION, ROADS, DATASET, CRS, grid_for, local_viirs_files,
    read_viirs, sha256, write_json, write_raster, utc,
)
from preparar_osm_pbf import prepare_index, verify_boundary, raster_from_index

VERSION = 'INT007.2c-v1'


class NoPBFCoverage(Exception):
    pass


def verify_source(pbf, boundary):
    sums = pbf.parent / 'SHA256SUMS'
    expected = {}
    for line in sums.read_text().splitlines():
        if line.strip():
            digest, name = line.split(maxsplit=1)
            expected[name.lstrip('*')] = digest.lower()
    for p in (pbf, boundary):
        if sha256(p) != expected.get(p.name):
            raise ValueError(f'Fuente PBF no verificada en SHA256SUMS: {p}')


def choose_pbf(catalog, crs, bounds):
    # Only complete installed pairs. Coverage is checked against the actual grid.
    candidates = sorted(catalog.rglob('*-latest.osm.pbf'), key=lambda p: (p.stat().st_size, str(p)))
    for pbf in candidates:
        boundary = pbf.with_name(pbf.name.removesuffix('-latest.osm.pbf') + '.geojson')
        if not boundary.is_file():
            print('PBF omitido: falta poligono', pbf, flush=True)
            continue
        try:
            geographic = verify_boundary(boundary, crs, bounds)
        except ValueError as exc:
            if 'no cubre toda la rejilla' in str(exc):
                continue
            raise
        verify_source(pbf, boundary)
        return pbf.resolve(), boundary.resolve(), geographic
    raise NoPBFCoverage('Ningun PBF local cubre toda la rejilla y margen de 250 m.')


def prepare_raster(pbf, boundary, geographic, crs, tr, w, h, bounds):
    db, index_spec = prepare_index(pbf, boundary)
    spec = dict(version=VERSION, pbf_sha256=index_spec['pbf_sha256'],
                boundary_sha256=index_spec['boundary_sha256'],
                index_manifest_sha256=sha256(db.parent/'manifest.json'),
                highway_classes=ROADS, crs=crs.to_string(), transform=list(tr)[:6],
                width=w, height=h, bounds=list(bounds), rasterization='all_touched centerlines')
    key = hashlib.sha256(json.dumps(spec,sort_keys=True,allow_nan=False).encode()).hexdigest()[:20]
    parent=pbf.parent/'rasters'; parent.mkdir(exist_ok=True)
    target=parent/key
    if target.exists():
        meta=json.loads((target/'manifest.json').read_text())
        if meta['configuration']!=spec or any(sha256(target/name)!=meta['files_sha256'][name] for name in ('OSM.tif','OSM.json')):
            raise ValueError('Cache raster PBF inconsistente: '+str(target))
        print('CACHE RASTER PBF VERIFICADA:',target,flush=True)
    else:
        roads, pixels, seconds = raster_from_index(db,geographic,crs,tr,w,h,bounds)
        with tempfile.TemporaryDirectory(dir=parent,prefix='.pbf_raster_') as d:
            stage=Path(d)/'data';stage.mkdir()
            write_raster(stage/'OSM.tif',pixels,crs,tr,None,'OSM binary road presence',
                         dict(source=ATTRIBUTION,provider='Geofabrik PBF',pbf_sha256=spec['pbf_sha256'],rasterization='all_touched centerlines'))
            write_json(stage/'OSM.json',dict(source='Geofabrik PBF via ogr2ogr/GeoPackage',attribution=ATTRIBUTION,
                pbf=str(pbf),pbf_sha256=spec['pbf_sha256'],boundary_sha256=spec['boundary_sha256'],index=str(db),
                index_manifest_sha256=spec['index_manifest_sha256'],highway_classes=ROADS,linear_geometries=len(roads),
                road_pixels=int(pixels.sum()),crs=crs.to_string(),transform=list(tr)[:6],bounds=list(bounds),
                width=w,height=h,pixel_size_m=abs(tr.a),extraction_rasterization_seconds=seconds,
                limitations='Contemporary OSM snapshot; GDAL lines layer; no relation-only roads.'))
            write_json(stage/'manifest.json',dict(configuration=spec,created_utc=utc(),
                       files_sha256={n:sha256(stage/n) for n in ('OSM.tif','OSM.json')}))
            stage.rename(target)
        print(f'PBF EXTRACCION Y RASTER: {len(roads)} vias | {int(pixels.sum())} pixeles | {seconds:.2f} s',flush=True)
    return target/'OSM.tif'


def exact_viirs(path,bbox,year):
    # INT004 requires all three files and an exact bbox. Do not silently crop/resample.
    files=local_viirs_files(path)
    for f in files:
        if not f.is_file(): raise FileNotFoundError(f)
    meta=json.loads(files[2].read_text())
    import numpy as np
    if meta['dataset']!=DATASET or meta['year']!=year or len(meta['monthly_ids'])!=12 or not np.allclose(meta['bbox_wgs84'],bbox,rtol=0,atol=1e-10):
        raise ValueError('VIIRS local no corresponde a la extension/anio solicitado.')
    return path


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bbox',nargs=4,type=float,required=True,metavar=('W','S','E','N'))
    p.add_argument('--year',type=int,required=True)
    p.add_argument('--res',type=float,default=10)
    p.add_argument('--crs')
    p.add_argument('--umbral',type=float,default=20)
    p.add_argument('--gee-project',default='iss-georef-research-rpz')
    p.add_argument('--cache',type=Path,default=Path.home()/'ISS_GeoRef_Proyecto/datos/referencias_regionales')
    p.add_argument('--osm-catalog',type=Path)
    p.add_argument('--osm-provider',choices=('auto','pbf','overpass'),default='auto')
    p.add_argument('--viirs-local',type=Path)
    p.add_argument('--comparar',type=Path)
    a=p.parse_args(argv)
    w,s,e,n=a.bbox
    from datetime import datetime,timezone
    if not (-180<w<e<180 and -80<=s<n<=84 and e-w<=6 and n-s<=6 and 1<=a.res<=1000 and math.isfinite(a.umbral) and a.umbral>=0 and 2013<=a.year<datetime.now(timezone.utc).year):
        p.error('Region, resolucion, umbral o anio fuera de limites INT004.')
    zone=min(60,max(1,int(math.floor(((w+e)/2+180)/6))+1))
    crs=CRS.from_user_input(a.crs or f'EPSG:{(32600 if (s+n)/2>=0 else 32700)+zone}')
    if not crs.is_projected or abs(crs.linear_units_factor[1]-1)>1e-10:
        p.error('CRS interno debe ser proyectado y metrico.')
    cache=a.cache.expanduser().resolve(); catalog=(a.osm_catalog or cache.parent/'OSM_PBF').expanduser().resolve()
    viirs=exact_viirs(a.viirs_local.expanduser().resolve(),a.bbox,a.year) if a.viirs_local else None
    osm=None
    if a.osm_provider!='overpass':
        if viirs is None:
            # Exact native VIIRS cache, distinct from the larger search raster.
            from localizar_viirs_orbital import viirs_cache
            viirs=viirs_cache(cache.parent/'viirs_regional',a.bbox,a.year,a.gee_project)
        tr,width,height,bounds=grid_for(viirs,crs,a.res)
        try:
            pbf,boundary,geographic=choose_pbf(catalog,crs,bounds)
        except NoPBFCoverage as exc:
            print('SIN COBERTURA PBF:',exc,flush=True)
            if a.osm_provider=='pbf': return 3
            print('PROVEEDOR OSM: Overpass (alternativa autorizada por modo auto)',flush=True)
        else:
            print('PROVEEDOR OSM: Geofabrik PBF',pbf,flush=True)
            osm=prepare_raster(pbf,boundary,geographic,crs,tr,width,height,bounds)
    else:
        print('PROVEEDOR OSM: Overpass (seleccion explicita)',flush=True)
    cmd=[sys.executable,'-u',str(Path(__file__).with_name('generar_referencia_regional.py')),
         '--bbox',*map(str,a.bbox),'--year',str(a.year),'--res',str(a.res),'--crs',crs.to_string(),
         '--umbral',str(a.umbral),'--gee-project',a.gee_project,'--cache',str(cache)]
    if viirs is not None: cmd+=['--viirs-local',str(viirs)]
    if osm is not None: cmd+=['--osm-local',str(osm)]
    if a.comparar: cmd+=['--comparar',str(a.comparar.resolve())]
    return subprocess.run(cmd).returncode


if __name__=='__main__':
    sys.exit(main())
