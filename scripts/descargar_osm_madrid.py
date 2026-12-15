#!/usr/bin/env python3
"""EXP001/T07: download OSM roads and rasterize to a reproducible 10 m grid."""
import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds
from shapely.geometry import box
from PIL import Image

CRS = 'EPSG:25830'
RES = 10
ROADS = ['motorway', 'trunk', 'primary', 'secondary', 'tertiary',
         'unclassified', 'residential', 'living_street', 'service',
         'motorway_link', 'trunk_link', 'primary_link', 'secondary_link',
         'tertiary_link']
ATTRIBUTION = 'OpenStreetMap contributors (ODbL); https://www.openstreetmap.org/copyright'


def grid_from_viirs(path):
    with rasterio.open(path) as src:
        if not src.crs:
            raise ValueError('VIIRS sin CRS')
        west, south, east, north = transform_bounds(src.crs, CRS, *src.bounds, densify_pts=41)
    west, south = math.floor(west / RES) * RES, math.floor(south / RES) * RES
    east, north = math.ceil(east / RES) * RES, math.ceil(north / RES) * RES
    width, height = (east - west) // RES, (north - south) // RES
    if not (0 < width <= 10000 and 0 < height <= 10000):
        raise ValueError(f'Rejilla inesperada: {width} x {height}')
    return from_origin(west, north, RES, RES), width, height, (west, south, east, north)


def download_roads(bounds, cache):
    import osmnx as ox
    ox.settings.use_cache = True
    ox.settings.cache_folder = str(cache)
    ox.settings.log_console = True
    ox.settings.requests_timeout = 180
    ox.settings.max_query_area_size = 400_000_000
    w, s, e, n = transform_bounds(CRS, 'EPSG:4326', *bounds, densify_pts=41)
    # A small margin prevents loss of roads along the output grid boundaries.
    query = box(w - .002, s - .002, e + .002, n + .002)
    print(f'OSMnx {ox.__version__}. Consultando Overpass (puede tardar)...', flush=True)
    gdf = ox.features_from_polygon(query, tags={'highway': ROADS})
    print(f'Elementos recuperados: {len(gdf)}', flush=True)
    return gdf, ox.__version__


def clean_roads(gdf, bounds):
    if gdf.crs is None:
        raise ValueError('Los datos OSM no tienen CRS')
    roads = gdf.loc[gdf.geometry.geom_type.isin(['LineString', 'MultiLineString'])].copy()
    if 'highway' in roads.columns:
        roads = roads.loc[roads['highway'].map(lambda v: isinstance(v, str) and v in ROADS)].copy()
    else:
        raise ValueError('No se encontro el atributo highway')
    roads = roads.to_crs(CRS)
    roads = roads.loc[roads.geometry.notna() & ~roads.geometry.is_empty].copy()
    roads.geometry = roads.geometry.intersection(box(*bounds))
    roads = roads.loc[roads.geometry.geom_type.isin(['LineString', 'MultiLineString']) & ~roads.geometry.is_empty].copy()
    if roads.empty:
        raise ValueError('No hay carreteras validas en la rejilla')
    return roads[['highway', 'geometry']].reset_index(drop=True)


def rasterize_roads(roads, transform, width, height):
    data = rasterize(((geom, 1) for geom in roads.geometry), out_shape=(height, width),
                     transform=transform, fill=0, all_touched=True, dtype='uint8')
    if not data.any():
        raise ValueError('El raster no contiene carreteras')
    return data


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--proyecto', type=Path, default=Path.home() / 'ISS_GeoRef_Proyecto')
    p.add_argument('--vector-local', type=Path, help='Use previously downloaded roads with highway attribute instead of Overpass')
    args = p.parse_args()
    import geopandas as gpd
    root = args.proyecto.expanduser() / 'datos/Madrid/referencias'
    viirs = root / 'VIIRS/Madrid_VIIRS_2021.tif'
    out = root / 'OSM'
    out.mkdir(parents=True, exist_ok=True)
    tif = out / 'Madrid_OSM_10m.tif'
    vector = out / 'Madrid_OSM_calles.gpkg'
    png = out / 'Madrid_OSM_10m_vista.png'
    meta = out / 'Madrid_OSM_10m.json'
    if any(f.exists() for f in (tif, vector, png, meta)):
        raise SystemExit('Ya existe alguna salida. No se sobrescribe. Conserva o renombra las salidas antes de repetir.')
    transform, width, height, bounds = grid_from_viirs(viirs)
    print(f'Rejilla: {width} x {height}, {CRS}, {RES} m/pixel', flush=True)
    if args.vector_local:
        gdf = gpd.read_file(args.vector_local)
        version = None
    else:
        gdf, version = download_roads(bounds, out / 'cache_overpass')
    roads = clean_roads(gdf, bounds)
    print(f'Geometrias lineales: {len(roads)}. Rasterizando...', flush=True)
    data = rasterize_roads(roads, transform, width, height)
    # Stage all outputs, to avoid mistaking partial files for finished products.
    import tempfile
    with tempfile.TemporaryDirectory(dir=out, prefix='.osm_tmp_') as d:
        d = Path(d)
        roads.to_file(d / vector.name, layer='calles', driver='GPKG', index=False)
        with rasterio.open(d / tif.name, 'w', driver='GTiff', width=width, height=height,
                           count=1, dtype='uint8', crs=CRS, transform=transform,
                           compress='deflate', tiled=True) as dst:
            dst.write(data, 1)
            dst.set_band_description(1, 'OSM road presence: 0=no selected road; 1=road')
            dst.update_tags(source=ATTRIBUTION, rasterization='all_touched centerlines')
        with rasterio.open(d / tif.name) as src:
            if src.crs.to_epsg() != 25830 or src.shape != (height, width) or not np.array_equal(src.read(1), data):
                raise ValueError('Fallo de verificacion del GeoTIFF')
        img = Image.fromarray(data * 255)
        img.thumbnail((1200, 1200), Image.Resampling.BOX)
        # Stretch only the preview, preserving the original binary GeoTIFF.
        img = img.point([int(255 * (i / 255) ** .55) for i in range(256)])
        img.save(d / png.name)
        metadata = {'experiment': 'EXP001/T07', 'attribution': ATTRIBUTION,
                    'created_utc': datetime.now(timezone.utc).isoformat(),
                    'source': 'local vector' if args.vector_local else 'OSM via Overpass; latest available/cached, not historical 2021',
                    'local_vector': str(args.vector_local) if args.vector_local else None,
                    'osmnx_version': version, 'viirs_grid_source': viirs.name,
                    'crs': CRS, 'pixel_size_m': RES, 'bounds': bounds,
                    'transform': list(transform)[:6], 'width': width, 'height': height,
                    'highway_classes': ROADS, 'linear_geometries': len(roads),
                    'road_pixels': int(data.sum()), 'road_fraction': float(data.mean()),
                    'rasterization': 'all_touched centerlines; no measured widths or illumination',
                    'nodata': None, 'note': 'UTM rectangular envelope of native VIIRS grid; outside VIIRS coverage will be masked at fusion'}
        (d / meta.name).write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
        for f in (vector, tif, png, meta):
            (d / f.name).replace(f)
    print(f'Pixeles de carretera: {int(data.sum())} / {data.size} ({100 * data.mean():.2f}%)')
    for f in (vector, tif, png, meta):
        print(f'Guardado: {f}')
    print('T07: raster verificado. Falta inspeccion visual.')


if __name__ == '__main__':
    main()
