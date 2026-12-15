#!/usr/bin/env python3
"""INT007.2b: index a Geofabrik PBF, rasterize a cached reference grid, compare.
No network calls. Reuses INT004's local input interface.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import numpy as np
import pyogrio
import rasterio
from pyproj import Transformer
from shapely import segmentize
from shapely.geometry import box, shape
from shapely.ops import transform as transform_geom, unary_union

from generar_referencia_regional import (
    ROADS, ATTRIBUTION, grid_for, write_raster, write_json, utc, sha256,
    rasterize_roads,
)

VERSION = 'INT007.2b-v1'
LAYER = 'calles'


def inspect_index(path):
    info = pyogrio.read_info(path, layer=LAYER)
    if not info['crs'] or 'highway' not in info['fields'] or info['features'] <= 0:
        raise ValueError('GeoPackage sin vias, CRS o atributo highway.')
    with sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True) as db:
        row = db.execute('SELECT column_name FROM gpkg_geometry_columns WHERE table_name=?', (LAYER,)).fetchone()
        if row is None:
            raise ValueError('Falta columna geometrica.')
        rtree = f'rtree_{LAYER}_{row[0]}'
        if not db.execute('SELECT 1 FROM sqlite_master WHERE name=? AND type=?', (rtree, 'table')).fetchone():
            raise ValueError('Falta indice espacial RTree.')
        n = db.execute(f'SELECT COUNT(*) FROM "{rtree}"').fetchone()[0]
        if n != info['features']:
            raise ValueError(f'Indice incompleto: {n} / {info["features"]}')
    return int(info['features']), info['crs']


def index_command(exe, pbf, dest):
    where = 'highway IN (' + ','.join("'" + v + "'" for v in ROADS) + ')'
    # No -spat on OSM input: preserve complete ways before spatial filtering.
    return [exe, '-f', 'GPKG', str(dest), str(pbf), 'lines',
            '-where', where, '-select', 'osm_id,highway', '-nln', LAYER,
            '-lco', 'SPATIAL_INDEX=YES']


def prepare_index(pbf, boundary):
    exe = shutil.which('ogr2ogr')
    if not exe:
        raise RuntimeError('No se encuentra ogr2ogr.')
    spec = dict(version=VERSION, pbf_sha256=sha256(pbf),
                boundary_sha256=sha256(boundary), highway_classes=ROADS,
                source_layer='lines', ogr2ogr_version=subprocess.check_output([exe, '--version'], text=True).strip())
    key = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:20]
    parent = pbf.parent / 'indices'; parent.mkdir(exist_ok=True)
    final = parent / key
    db = final / 'calles.gpkg'
    if final.exists():
        meta = json.loads((final / 'manifest.json').read_text())
        if meta['configuration'] != spec or sha256(db) != meta['gpkg_sha256']:
            raise ValueError('Indice en cache no coincide con sus hashes.')
        n, crs = inspect_index(db)
        print(f'INDICE REUTILIZADO: {db} | {n} vias')
    else:
        print('Convirtiendo vias del PBF a GeoPackage (lectura local completa)...', flush=True)
        start = time.perf_counter()
        with tempfile.TemporaryDirectory(dir=parent, prefix='.index_') as tmp:
            stage = Path(tmp) / 'products'; stage.mkdir()
            dest = stage / 'calles.gpkg'
            subprocess.run(index_command(exe, pbf, dest), check=True)
            n, crs = inspect_index(dest)
            if sha256(pbf) != spec['pbf_sha256'] or sha256(boundary) != spec['boundary_sha256']:
                raise ValueError('Las fuentes cambiaron durante la conversion.')
            write_json(stage / 'manifest.json', dict(configuration=spec, created_utc=utc(),
                       pbf=str(pbf), boundary=str(boundary), features=n, crs=crs,
                       gpkg_sha256=sha256(dest), attribution=ATTRIBUTION,
                       conversion_seconds=time.perf_counter()-start))
            stage.rename(final)
        print(f'INDICE CREADO: {db} | {n} vias | {time.perf_counter()-start:.2f} s')
    return db, spec


def boundary_geometry(path):
    obj = json.loads(path.read_text())
    if obj['type'] == 'FeatureCollection':
        geom = unary_union([shape(f['geometry']) for f in obj['features'] if f.get('geometry')])
    elif obj['type'] == 'Feature':
        geom = shape(obj['geometry'])
    else:
        geom = shape(obj)
    if geom.is_empty or not geom.is_valid or geom.geom_type not in ('Polygon', 'MultiPolygon'):
        raise ValueError('Poligono de cobertura Geofabrik invalido.')
    return geom


def verify_boundary(boundary, crs, bounds):
    # Enclose the actual metric grid plus a small edge margin, not just requested bbox.
    geographic = transform_geom(Transformer.from_crs(crs, 4326, always_xy=True).transform,
                                segmentize(box(*bounds).buffer(250), 1000))
    if not boundary_geometry(boundary).covers(geographic):
        raise ValueError('El poligono de Geofabrik no cubre toda la rejilla y margen de 250 m.')
    return geographic


def raster_from_index(db, geographic, crs, tr, width, height, bounds):
    info = pyogrio.read_info(db, layer=LAYER)
    query = transform_geom(Transformer.from_crs(4326, info['crs'], always_xy=True).transform, geographic)
    start = time.perf_counter()
    roads = pyogrio.read_dataframe(db, layer=LAYER, columns=['highway'], bbox=query.bounds)
    roads = roads.loc[roads.geometry.notna() & ~roads.geometry.is_empty &
                      roads.geometry.geom_type.isin(['LineString','MultiLineString']) & roads.highway.isin(ROADS)].copy()
    roads = roads.to_crs(crs)
    roads.geometry = roads.geometry.intersection(box(*bounds))
    roads = roads.loc[roads.geometry.geom_type.isin(['LineString','MultiLineString']) & ~roads.geometry.is_empty].copy()
    if roads.empty:
        raise ValueError('No hay vias seleccionadas en la rejilla.')
    pixels = rasterize_roads(roads, tr, width, height)
    return roads, pixels, time.perf_counter()-start


def compare_rasters(a, b):
    with rasterio.open(a) as src, rasterio.open(b) as dst:
        if (src.crs, src.transform, src.shape, src.nodata) != (dst.crs, dst.transform, dst.shape, dst.nodata):
            raise ValueError('Rejillas incompatibles en comparacion.')
        valid = src.read_masks(1) > 0
        if not np.array_equal(valid, dst.read_masks(1) > 0):
            raise ValueError('Mascaras distintas en comparacion.')
        x = (src.read(1) == 1) & valid; y = (dst.read(1) == 1) & valid
        both = int(np.count_nonzero(x & y)); union = int(np.count_nonzero(x | y))
        return dict(valid_pixels=int(valid.sum()), road_pixels_overpass=int(x.sum()),
                    road_pixels_pbf=int(y.sum()), common_road_pixels=both,
                    only_overpass=int(np.count_nonzero(x & ~y)), only_pbf=int(np.count_nonzero(y & ~x)),
                    jaccard=both/union if union else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pbf', type=Path, required=True)
    p.add_argument('--boundary', type=Path, required=True)
    p.add_argument('--baseline', type=Path, required=True, help='Previous INT004 regional cache directory')
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args()
    pbf, boundary, base, out = [x.expanduser().resolve() for x in (args.pbf,args.boundary,args.baseline,args.out)]
    start = time.perf_counter()
    meta = json.loads((base/'manifest.json').read_text()); cfg = meta['configuration']
    if cfg['highway_classes'] != ROADS or cfg['osm_mode'] != 'Overpass':
        raise ValueError('Control de Overpass incompatible.')
    if not all(sha256(base/name)==digest for name,digest in meta['files_sha256'].items()):
        raise ValueError('Cache de referencia anterior inconsistente.')
    if out.exists():
        raise ValueError('La salida ya existe; no se sobrescribe.')
    with rasterio.open(base/'OSM.tif') as ds:
        crs, tr, w, h, bounds = ds.crs, ds.transform, ds.width, ds.height, tuple(ds.bounds)
    if grid_for(base/'VIIRS.tif', crs, cfg['resolution_m']) != (tr,w,h,bounds):
        raise ValueError('La rejilla anterior no coincide con el generador regional.')
    geographic = verify_boundary(boundary, crs, bounds)
    print(f'COBERTURA: rejilla {w} x {h}, {crs}, dentro del extracto Geofabrik.')
    db, spec = prepare_index(pbf, boundary)
    roads, pixels, seconds = raster_from_index(db, geographic, crs, tr,w,h,bounds)
    out.mkdir(parents=True, exist_ok=False)
    osm = out/'OSM_PBF.tif'
    write_raster(osm,pixels,crs,tr,None,'OSM binary road presence',
                 dict(source=ATTRIBUTION, provider='Geofabrik PBF', pbf_sha256=spec['pbf_sha256'], rasterization='all_touched centerlines'))
    write_json(osm.with_suffix('.json'),dict(source='Geofabrik PBF via ogr2ogr/GeoPackage',attribution=ATTRIBUTION,
               pbf=str(pbf),pbf_sha256=spec['pbf_sha256'],boundary_sha256=spec['boundary_sha256'],index=str(db),
               highway_classes=ROADS,linear_geometries=len(roads),road_pixels=int(pixels.sum()),
               crs=crs.to_string(),transform=list(tr)[:6],bounds=bounds,width=w,height=h,
               pixel_size_m=cfg['resolution_m'],extraction_rasterization_seconds=seconds,
               limitations='OSM contemporary snapshot; lines layer only, no highway-tagged relation-only features.'))
    print(f'EXTRACCION Y RASTER: {len(roads)} vias | {int(pixels.sum())} pixeles | {seconds:.2f} s', flush=True)
    cmd = [sys.executable,'-u',str(Path(__file__).with_name('generar_referencia_regional.py')),
           '--bbox',*map(str,cfg['bbox']),'--year',str(cfg['year']),'--res',str(cfg['resolution_m']),
           '--crs',cfg['crs'],'--umbral',str(cfg['threshold']),'--gee-project',cfg['gee_project'],
           '--viirs-local',str(base/'VIIRS.tif'),'--osm-local',str(osm),'--cache',str(base.parent)]
    result = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (out/'generacion.log').write_text(result.stdout)
    print(result.stdout, end='', flush=True)
    result.check_returncode()
    final = Path(next(s.split(':',1)[1].strip() for s in reversed(result.stdout.splitlines()) if s.startswith('RESULTADOS:')))
    report = dict(overpass_reference=str(base),pbf_reference=str(final),index=str(db),
                  extraction_rasterization_seconds=seconds, total_seconds=time.perf_counter()-start,
                  OSM=compare_rasters(base/'OSM.tif',final/'OSM.tif'),
                  OSM_VIIRS=compare_rasters(base/'OSM_VIIRS.tif',final/'OSM_VIIRS.tif'))
    write_json(out/'comparacion.json',report)
    print('COMPARACION: '+json.dumps(report,indent=2))
    print('RESULTADOS:',out)


if __name__ == '__main__':
    main()
