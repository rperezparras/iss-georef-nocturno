#!/usr/bin/env python3
"""INT004.1: regional OSM and VIIRS lit-road references with verified cache.
Reuses the original Madrid modules; no dependency installation or code patching.
"""
import argparse
import hashlib
import json
import math
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds, reproject, Resampling
from shapely.geometry import box
from descargar_osm_madrid import ROADS, ATTRIBUTION, rasterize_roads
from fusionar_osm_viirs_madrid import fuse, sha256, preview

VERSION = 'INT004.1-v1'
DATASET = 'NOAA/VIIRS/DNB/MONTHLY_V1/VCMSLCFG'
NODATA = -9999.0


def utc():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def grid_for(viirs, crs, res):
    with rasterio.open(viirs) as src:
        w, s, e, n = transform_bounds(src.crs, crs, *src.bounds, densify_pts=41)
    w, s = math.floor(w/res)*res, math.floor(s/res)*res
    e, n = math.ceil(e/res)*res, math.ceil(n/res)*res
    width, height = round((e-w)/res), round((n-s)/res)
    if not (0 < width <= 10000 and 0 < height <= 10000 and width*height <= 40_000_000):
        raise ValueError(f'Rejilla demasiado grande: {width} x {height}; recorta la region o aumenta resolucion.')
    return from_origin(w, n, res, res), width, height, (w,s,e,n)


def write_raster(path, data, crs, transform, nodata, description, tags):
    with rasterio.open(path, 'w', driver='GTiff', width=data.shape[1], height=data.shape[0],
                       count=1, dtype=data.dtype, crs=crs, transform=transform,
                       nodata=nodata, compress='deflate', tiled=True) as dst:
        dst.write(data, 1)
        dst.set_band_description(1, description)
        dst.update_tags(**tags)
    with rasterio.open(path) as src:
        if src.crs != crs or src.transform != transform or src.nodata != nodata or not np.array_equal(src.read(1), data):
            raise ValueError(f'Fallo verificando {path.name}')


def download_native_blocks(image, grid, request_get, tile_size=1024):
    """Fetch aligned native-grid windows, permitting empty individual tiles.

    Keep aggregation on the server unchanged. No reprojection or interpolation
    is performed during assembly; all windows are disjoint and exhaustive.
    """
    from rasterio.io import MemoryFile
    from rasterio.transform import Affine
    import time
    import requests
    crs, transform, width, height = grid
    if not (1 <= tile_size <= 1024 and 0 < width*height <= 16_000_000):
        raise ValueError('Dimensiones de mosaico VIIRS no validas.')
    radiance = np.full((height,width), NODATA, dtype=np.float32)
    coverage = np.zeros((height,width), dtype=np.float32)
    blocks = []
    total = math.ceil(width/tile_size)*math.ceil(height/tile_size)
    for row in range(0,height,tile_size):
        for col in range(0,width,tile_size):
            w,h = min(tile_size,width-col),min(tile_size,height-row)
            tr = transform * Affine.translation(col,row)
            params = dict(crs=crs.to_string(),crs_transform=list(tr)[:6],
                          dimensions=[w,h],format='GEO_TIFF')
            print(f'  VIIRS bloque {len(blocks)+1}/{total}: col {col}, fila {row}, {w} x {h}',flush=True)
            for attempt in range(3):
                try:
                    response = request_get(image.getDownloadURL(params), timeout=(30,180))
                    response.raise_for_status()
                    break
                except (requests.Timeout,requests.ConnectionError,requests.HTTPError) as exc:
                    status = getattr(getattr(exc,'response',None),'status_code',None)
                    retryable = isinstance(exc,(requests.Timeout,requests.ConnectionError)) or status in (429,500,502,503,504)
                    if not retryable or attempt == 2:
                        raise
                    print(f'  Reintento VIIRS {attempt+1}/2 (error transitorio)',flush=True)
                    time.sleep(2**(attempt+1))
            with MemoryFile(response.content) as mem, mem.open() as src:
                if (src.count,src.width,src.height)!=(2,w,h) or src.crs!=crs or not src.transform.almost_equals(tr,precision=1e-8):
                    raise ValueError(f'Bloque VIIRS con rejilla incorrecta: col {col}, fila {row}')
                rad,cov = src.read().astype(np.float32)
            if not np.isfinite(cov).all() or np.any(cov<0):
                raise ValueError('Cobertura VIIRS no valida en bloque.')
            valid=(cov>0)&np.isfinite(rad)&(rad!=NODATA)
            if np.any((cov>0)&~valid):
                raise ValueError('Radiancia ausente con cobertura positiva en bloque.')
            rad[~valid]=NODATA
            radiance[row:row+h,col:col+w]=rad
            coverage[row:row+h,col:col+w]=cov
            blocks.append(dict(col=col,row=row,width=w,height=h,valid_pixels=int(valid.sum())))
    valid=coverage>0
    if not valid.any():
        raise ValueError('No hay observaciones VIIRS validas en el mosaico.')
    if sum(b['width']*b['height'] for b in blocks)!=width*height or sum(b['valid_pixels'] for b in blocks)!=int(valid.sum()):
        raise ValueError('Mosaico VIIRS incompleto o inconsistente.')
    return radiance,coverage,valid,blocks


def download_viirs(out, bbox, year, project):
    import ee
    import requests
    from descargar_viirs_madrid import native_grid, read_download, write_band
    ee.Initialize(project=project)
    collection = ee.ImageCollection(DATASET).filterDate(f'{year}-01-01', f'{year+1}-01-01').sort('system:time_start')
    ids = collection.aggregate_array('system:index').getInfo()
    if len(ids) != 12:
        raise ValueError(f'VIIRS: se requieren 12 meses completos; disponibles: {len(ids)}')
    projection = ee.Image(collection.first()).select('avg_rad').projection()
    grid = native_grid(projection.getInfo(), bbox=bbox)
    crs, transform, width, height = grid
    if width*height > 16_000_000:
        raise ValueError('Rejilla VIIRS superior a 16 millones de pixeles; limite de memoria de esta version.')
    def weighted(image):
        rad = image.select('avg_rad').toFloat()
        weight = image.select('cf_cvg').toFloat().updateMask(rad.mask()).unmask(0)
        return rad.multiply(weight).unmask(0).rename('weighted_rad').addBands(weight.rename('observations'))
    sums = collection.map(weighted).sum().setDefaultProjection(projection)
    cov = sums.select('observations')
    rad = sums.select('weighted_rad').divide(cov).updateMask(cov.gt(0)).unmask(NODATA).rename('radiance')
    image = rad.addBands(cov).toFloat()
    if width*height <= 2_000_000:
        url = image.getDownloadURL({'crs':crs.to_string(), 'crs_transform':list(transform)[:6],
                   'dimensions':[width,height], 'format':'GEO_TIFF'})
        print(f'Descargando VIIRS {year}: {width} x {height}', flush=True)
        r = requests.get(url, timeout=(30,180)); r.raise_for_status()
        rad, cov, valid = read_download(r.content, grid)
        blocks = None
    else:
        print(f'Descargando VIIRS {year} por bloques: {width} x {height}', flush=True)
        rad, cov, valid, blocks = download_native_blocks(image, grid, requests.get)
    write_band(out/'VIIRS.tif', rad, grid, NODATA, 'Annual weighted radiance', 'nW cm-2 sr-1')
    write_band(out/'VIIRS_observaciones.tif', cov, grid, None, 'Cloud-free observation count', 'count')
    meta = dict(dataset=DATASET,year=year,monthly_ids=ids,bbox_wgs84=bbox,
               aggregation='sum(avg_rad * cf_cvg) / sum(cf_cvg), valid radiance only',
               crs=crs.to_string(), transform=list(transform)[:6],width=width,height=height,
               valid_pixels=int(valid.sum()), downloaded_utc=utc())
    if blocks is not None:
        meta['download_method'] = 'Native grid integer windows; exact mosaic without resampling'
        meta['download_blocks'] = blocks
    write_json(out/'VIIRS.json', meta)


def local_viirs_files(path):
    return [path, path.with_name(path.stem+'_observaciones.tif'), path.with_suffix('.json')]


def import_viirs(out, path, bbox, year):
    srcs = local_viirs_files(path)
    meta = json.loads(srcs[2].read_text())
    if (meta['dataset'] != DATASET or meta['year'] != year or len(meta['monthly_ids']) != 12 or
        not np.allclose(meta['bbox_wgs84'], bbox, rtol=0, atol=1e-10)):
        raise ValueError('Metadatos VIIRS locales incompatibles con la region o el periodo solicitado.')
    for src, name in zip(srcs, ['VIIRS.tif','VIIRS_observaciones.tif','VIIRS.json']):
        shutil.copy2(src, out/name)


def read_viirs(out, bbox):
    with rasterio.open(out/'VIIRS.tif') as v, rasterio.open(out/'VIIRS_observaciones.tif') as c:
        if (v.count != 1 or c.count != 1 or not v.crs or v.nodata != NODATA or
            (v.crs,v.transform,v.shape) != (c.crs,c.transform,c.shape)):
            raise ValueError('Rejillas VIIRS/cobertura incompatibles.')
        rad = v.read(1, masked=True); cov = c.read(1)
        valid = ~np.ma.getmaskarray(rad) & np.isfinite(rad.data)
        if not np.isfinite(cov).all() or np.any(cov < 0) or not np.array_equal(valid, cov > 0) or not valid.any():
            raise ValueError('Cobertura VIIRS incompatible con la radiancia.')
        w,s,e,n = transform_bounds(v.crs,'EPSG:4326',*v.bounds, densify_pts=41)
        if w > bbox[0]+1e-8 or s > bbox[1]+1e-8 or e < bbox[2]-1e-8 or n < bbox[3]-1e-8:
            raise ValueError('VIIRS no cubre toda la region solicitada.')
        return rad.data, valid, v.crs, v.transform


def download_osm(out, cache, crs, transform, width, height, bounds):
    import osmnx as ox
    ox.settings.use_cache = True
    ox.settings.cache_folder = str(cache)
    ox.settings.log_console = True
    ox.settings.requests_timeout = 180
    ox.settings.max_query_area_size = 400_000_000
    w,s,e,n = transform_bounds(crs,'EPSG:4326',*bounds,densify_pts=41)
    if w >= e or w-.002 < -180 or e+.002 > 180 or s-.002 < -90 or n+.002 > 90:
        raise ValueError('Region Overpass no compatible con esta version (antimeridiano/polos).')
    print('Descargando vias OSM (Overpass, con cache)...', flush=True)
    gdf = ox.features_from_polygon(box(w-.002,s-.002,e+.002,n+.002), tags={'highway':ROADS})
    if gdf.crs is None or 'highway' not in gdf.columns:
        raise ValueError('OSM: CRS o atributo highway ausente.')
    roads = gdf.loc[gdf.geometry.geom_type.isin(['LineString','MultiLineString'])].copy()
    roads = roads.loc[roads['highway'].map(lambda x:isinstance(x,str) and x in ROADS)].to_crs(crs)
    roads = roads.loc[roads.geometry.notna() & ~roads.geometry.is_empty].copy()
    roads.geometry = roads.geometry.intersection(box(*bounds))
    roads = roads.loc[roads.geometry.geom_type.isin(['LineString','MultiLineString']) & ~roads.geometry.is_empty].copy()
    if roads.empty:
        raise ValueError('Sin vias OSM validas en esta region.')
    roads = roads[['highway','geometry']].reset_index(drop=True)
    roads.to_file(out/'OSM_calles.gpkg', layer='calles',driver='GPKG',index=False)
    data = rasterize_roads(roads,transform,width,height)
    write_raster(out/'OSM.tif',data,crs,transform,None,'OSM binary road presence',{'source':ATTRIBUTION,'rasterization':'all_touched centerlines'})
    write_json(out/'OSM.json',dict(source='OSM via Overpass, current or cached; not historical',generated_utc=utc(),
               attribution=ATTRIBUTION,osmnx_version=ox.__version__,linear_geometries=len(roads),highway_classes=ROADS,
               crs=crs.to_string(),pixel_size_m=abs(transform.a),bounds=bounds,transform=list(transform)[:6],
               width=width,height=height,road_pixels=int(data.sum())))


def import_osm(out,path,crs,transform,width,height):
    meta = json.loads(path.with_suffix('.json').read_text())
    if meta['highway_classes'] != ROADS:
        raise ValueError('Clases OSM locales incompatibles.')
    with rasterio.open(path) as src:
        if (src.crs != crs or src.transform != transform or src.shape != (height,width) or src.count != 1 or src.nodata is not None):
            raise ValueError('Rejilla OSM local no coincide con la solicitada.')
    shutil.copy2(path,out/'OSM.tif')
    shutil.copy2(path.with_suffix('.json'),out/'OSM.json')


def compare(path, expected):
    with rasterio.open(path) as a, rasterio.open(expected) as b:
        same = (a.crs == b.crs and a.transform == b.transform and a.shape == b.shape and
                a.count == b.count == 1 and a.nodata == b.nodata and np.array_equal(a.read(1),b.read(1)) and
                np.array_equal(a.read_masks(1),b.read_masks(1)))
    if not same:
        raise ValueError('La referencia generada NO coincide con el control anterior.')
    print('CONTROL: coincidencia exacta de rejilla, valores y mascara con el raster anterior.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bbox',nargs=4,type=float,required=True,metavar=('W','S','E','N'))
    p.add_argument('--year',type=int,required=True)
    p.add_argument('--res',type=float,default=10)
    p.add_argument('--crs',help='CRS proyectado en metros; por defecto UTM WGS84')
    p.add_argument('--umbral',type=float,default=20)
    p.add_argument('--gee-project',default='iss-georef-research-rpz')
    p.add_argument('--cache',type=Path,default=Path.home()/'ISS_GeoRef_Proyecto/datos/referencias_regionales')
    p.add_argument('--viirs-local',type=Path,help='GeoTIFF con .json y _observaciones.tif contiguos')
    p.add_argument('--osm-local',type=Path,help='Raster binario con .json contiguo, en rejilla exacta')
    p.add_argument('--comparar',type=Path,help='Verificar igualdad con referencia sintetica anterior')
    args=p.parse_args()
    w,s,e,n = args.bbox
    if not (-180<w<e<180 and -80<=s<n<=84 and e-w<=6 and n-s<=6):
        p.error('Solo regiones regionales sin cruce de antimeridiano, entre 80S y 84N y <=6 grados por eje.')
    if not (math.isfinite(args.res) and 1<=args.res<=1000 and math.isfinite(args.umbral) and args.umbral>=0 and 2013<=args.year<datetime.now(timezone.utc).year):
        p.error('Resolucion 1-1000 m, umbral >=0 y anio completo desde 2013.')
    zone = min(60,max(1,int(math.floor(((w+e)/2+180)/6))+1))
    crs = CRS.from_user_input(args.crs or f'EPSG:{(32600 if (s+n)/2>=0 else 32700)+zone}')
    if not crs.is_projected or abs(crs.linear_units_factor[1]-1)>1e-10:
        p.error('El CRS interno debe ser proyectado y metrico.')
    local = {}
    for path in ([*local_viirs_files(args.viirs_local)] if args.viirs_local else []) + ([args.osm_local,args.osm_local.with_suffix('.json')] if args.osm_local else []):
        local[str(path.resolve())]=sha256(path)
    spec=dict(version=VERSION,bbox=args.bbox,year=args.year,resolution_m=args.res,crs=crs.to_string(),threshold=args.umbral,
              dataset=DATASET,gee_project=args.gee_project,highway_classes=ROADS,local_inputs=local,
              viirs_mode='local' if args.viirs_local else 'GEE',osm_mode='local' if args.osm_local else 'Overpass')
    key=hashlib.sha256(json.dumps(spec,sort_keys=True,allow_nan=False).encode()).hexdigest()[:20]
    cache=args.cache.expanduser().resolve(); cache.mkdir(parents=True,exist_ok=True)
    final=cache/key
    if final.exists():
        meta=json.loads((final/'manifest.json').read_text())
        if meta['configuration']!=spec or not all(sha256(final/name)==digest for name,digest in meta['files_sha256'].items()):
            raise ValueError('Cache inconsistente; conservarla y revisar antes de regenerar.')
        print('CACHE VERIFICADA: no se realizan descargas.')
    else:
        with tempfile.TemporaryDirectory(dir=cache,prefix='.int004_') as stage:
            out=Path(stage)/'products'; out.mkdir()
            if args.viirs_local:
                print('VIIRS: reutilizando datos locales.')
                import_viirs(out,args.viirs_local,args.bbox,args.year)
            else:
                download_viirs(out,args.bbox,args.year,args.gee_project)
            rad,valid,vcrs,vt=read_viirs(out,args.bbox)
            transform,width,height,bounds=grid_for(out/'VIIRS.tif',crs,args.res)
            print(f'Rejilla: {width} x {height}, {crs}, {args.res:g} m')
            if args.osm_local:
                print('OSM: reutilizando raster local.')
                import_osm(out,args.osm_local,crs,transform,width,height)
            else:
                download_osm(out,cache/'overpass',crs,transform,width,height,bounds)
            with rasterio.open(out/'OSM.tif') as src:
                roads=src.read(1)
            if not np.isin(roads,[0,1]).all() or not roads.any():
                raise ValueError('OSM: raster binario vacio o invalido.')
            native=np.where(valid,rad>args.umbral,255).astype(np.uint8)
            aligned=np.full((height,width),255,dtype=np.uint8)
            reproject(native,aligned,src_crs=vcrs,src_transform=vt,src_nodata=255,
                      dst_crs=crs,dst_transform=transform,dst_nodata=255,resampling=Resampling.nearest)
            result,stats=fuse(roads,aligned)
            write_raster(out/'OSM_VIIRS.tif',result,crs,transform,255,'Synthetic lit-road proxy, not observed radiance',
                         dict(source_osm=ATTRIBUTION,source_viirs=DATASET,year=str(args.year),threshold_radiance=str(args.umbral),resampling='nearest'))
            preview(result).save(out/'OSM_VIIRS_vista.png')
            if args.comparar: compare(out/'OSM_VIIRS.tif',args.comparar)
            meta=dict(configuration=spec,created_utc=utc(),grid=dict(width=width,height=height,transform=list(transform)[:6],bounds=bounds),
                      stats=stats,usable_lit_roads=bool(stats['retained_road_pixels']),
                      limitations='VIIRS weighting on native pixels; OSM current/cached or local, not necessarily historical; 10 m sampling does not imply 10 m radiance; no global search or tiling.',
                      files_sha256={f.name:sha256(f) for f in sorted(out.iterdir()) if f.is_file()})
            write_json(out/'manifest.json',meta)
            out.rename(final)
    if args.comparar: compare(final/'OSM_VIIRS.tif',args.comparar)
    print(json.dumps(meta['stats'],indent=2))
    if not meta['usable_lit_roads']: print('AVISO: sin vias iluminadas al umbral elegido; no usar esta referencia para matching.')
    print('OSM:',final/'OSM.tif')
    print('OSM x VIIRS:',final/'OSM_VIIRS.tif')
    print('RESULTADOS:',final)


if __name__=='__main__':
    main()
