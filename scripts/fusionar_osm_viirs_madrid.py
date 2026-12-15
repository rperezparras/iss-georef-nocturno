#!/usr/bin/env python3
"""EXP001/T08: binary OSM x VIIRS references on the existing 10 m grid."""
import argparse
import hashlib
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from rasterio.warp import reproject, Resampling
from PIL import Image, ImageDraw

THRESHOLDS = (5, 10, 20)
NODATA = 255
ATTRIBUTION = 'OpenStreetMap contributors (ODbL); https://www.openstreetmap.org/copyright'


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def read_binary(src):
    a = src.read(1, masked=True)
    if not np.isin(a.compressed(), [0, 1]).all():
        raise ValueError(f'Raster no binario: {src.name}')
    return a.astype(np.uint8).filled(NODATA)


def align_mask(path, native_grid, grid):
    with rasterio.open(path) as src:
        if not src.crs or (src.crs, src.transform, src.shape) != native_grid:
            raise ValueError(f'Mascara no coincide con la rejilla VIIRS: {path.name}')
        a = read_binary(src)
        b = np.full(grid['shape'], NODATA, dtype=np.uint8)
        reproject(source=a, destination=b, src_transform=src.transform,
                  src_crs=src.crs, src_nodata=NODATA,
                  dst_transform=grid['transform'], dst_crs=grid['crs'],
                  dst_nodata=NODATA, resampling=Resampling.nearest)
    return b


def fuse(roads, mask):
    valid = (roads != NODATA) & (mask != NODATA)
    base = valid & (roads == 1)
    n = int(base.sum())
    if not valid.any() or not n:
        raise ValueError('No hay carreteras en la cobertura comun')
    out = np.full(roads.shape, NODATA, dtype=np.uint8)
    out[valid] = roads[valid] * mask[valid]
    retained = int(np.count_nonzero(out == 1))
    stats = dict(valid_pixels=int(valid.sum()), nodata_pixels=int((~valid).sum()),
                 roads_in_common_coverage=n, retained_road_pixels=retained,
                 retained_road_percent=100 * retained / n,
                 illuminated_area_percent=100 * np.count_nonzero(valid & (mask == 1)) / int(valid.sum()))
    return out, stats


def preview(data):
    # Display nodata as black only in PNG; GeoTIFF retains value 255 and nodata tag.
    img = Image.fromarray(np.where(data == 1, 255, 0).astype(np.uint8))
    img.thumbnail((900, 900), Image.Resampling.BOX)
    return img.point([int(255 * (i / 255) ** .55) for i in range(256)])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--proyecto', type=Path, default=Path.home() / 'ISS_GeoRef_Proyecto')
    args = p.parse_args()
    root = args.proyecto.expanduser() / 'datos/Madrid/referencias'
    osm = root / 'OSM/Madrid_OSM_10m.tif'
    viirs = root / 'VIIRS/Madrid_VIIRS_2021.tif'
    masks = {t: root / f'VIIRS/Madrid_VIIRS_2021_mascara_T{t:02d}.tif' for t in THRESHOLDS}
    outdir = root / 'sinteticas'
    outdir.mkdir(parents=True, exist_ok=True)
    stems = {t: f'Madrid_OSM_VIIRS_2021_T{t:02d}_10m' for t in THRESHOLDS}
    names = [f'{s}.{ext}' for s in stems.values() for ext in ('tif', 'png')]
    names += ['Madrid_OSM_VIIRS_comparativa.png', 'Madrid_OSM_VIIRS_2021.json']
    for path in [osm, viirs, *masks.values()]:
        if not path.is_file() or path.stat().st_size == 0:
            raise SystemExit(f'Falta archivo valido: {path}')
    if any((outdir / n).exists() for n in names):
        raise SystemExit('Ya existen salidas. No se sobrescriben; conserva o renombra antes de repetir.')
    with rasterio.open(osm) as src:
        if src.crs is None or src.crs.to_epsg() != 25830 or not np.allclose(src.res, (10,10)):
            raise ValueError('OSM no tiene la rejilla esperada EPSG:25830 a 10 m')
        roads = read_binary(src)
        grid = dict(crs=src.crs, transform=src.transform, shape=src.shape)
        profile = dict(driver='GTiff', width=src.width, height=src.height, count=1,
                       dtype='uint8', crs=src.crs, transform=src.transform,
                       nodata=NODATA, compress='deflate', tiled=True)
    with rasterio.open(viirs) as src:
        native_grid = (src.crs, src.transform, src.shape)
        native = src.read(1, masked=True)
        native_valid = ~np.ma.getmaskarray(native) & np.isfinite(native.data)
        # Check original masks agree with the documented thresholds and invalid pixels.
        for t, path in masks.items():
            with rasterio.open(path) as m:
                if (m.crs, m.transform, m.shape) != native_grid:
                    raise ValueError(f'Rejilla incompatible: {path.name}')
                if not np.array_equal(read_binary(m), np.where(native_valid, native.data > t, NODATA).astype(np.uint8)):
                    raise ValueError(f'Mascara incompatible con el umbral: {path.name}')
    print(f'Rejilla OSM: {roads.shape[1]} x {roads.shape[0]}, EPSG:25830, 10 m/pixel')
    meta = dict(experiment='EXP001/T08', created_utc=datetime.now(timezone.utc).isoformat(),
                method='OSM binary road presence multiplied by VIIRS threshold mask',
                resampling='nearest', nodata=NODATA, crs=grid['crs'].to_string(),
                transform=list(grid['transform'])[:6], width=roads.shape[1], height=roads.shape[0],
                sources={str(f.relative_to(root)): sha256(f) for f in [osm, viirs, *masks.values()]},
                attribution=ATTRIBUTION, note='Synthetic road proxy, not measured 10 m radiance; OSM snapshot not historical 2021.', results={})
    with tempfile.TemporaryDirectory(dir=outdir, prefix='.fusion_tmp_') as tmp:
        tmp = Path(tmp)
        panels = []
        previous = None
        for t in THRESHOLDS:
            mask = align_mask(masks[t], native_grid, grid)
            result, stats = fuse(roads, mask)
            if previous is not None and (not np.array_equal(previous == NODATA, result == NODATA) or np.any((result == 1) & (previous != 1))):
                raise ValueError('Las mascaras no son monotonas o tienen distinta cobertura')
            if not panels:
                panels.append(('OSM - cobertura comun', preview(np.where(result == NODATA, NODATA, roads))))
            previous = result
            filename = stems[t] + '.tif'
            with rasterio.open(tmp / filename, 'w', **profile) as dst:
                dst.write(result, 1)
                dst.set_band_description(1, 'Synthetic lit-road proxy: 0=absent, 1=retained, 255=nodata')
                dst.update_tags(source_osm=ATTRIBUTION, source_viirs='NOAA/VIIRS/DNB/MONTHLY_V1/VCMSLCFG 2021',
                                threshold_radiance=str(t), resampling='nearest', experiment='EXP001/T08')
            with rasterio.open(tmp / filename) as src:
                if src.nodata != NODATA or src.crs != grid['crs'] or src.transform != grid['transform'] or not np.array_equal(src.read(1), result):
                    raise ValueError(f'Fallo verificacion de {filename}')
            img = preview(result)
            img.save(tmp / (stems[t] + '.png'))
            panels.append((f'T{t:02d} - {stats["retained_road_percent"]:.1f}% de vias conservadas', img))
            meta['results'][filename] = dict(threshold=t, **stats)
            print(f'T{t:02d}: {stats["retained_road_pixels"]:,} / {stats["roads_in_common_coverage"]:,} pixeles de via conservados ({stats["retained_road_percent"]:.2f}%)', flush=True)
            print(f'  Cobertura sin datos: {stats["nodata_pixels"]:,} pixeles')
        w,h = panels[0][1].size
        pad, title = 16, 30
        sheet = Image.new('RGB', (2*w+3*pad, 2*(h+title)+3*pad), (23,23,23))
        draw = ImageDraw.Draw(sheet)
        for i,(label,img) in enumerate(panels):
            x = pad + (i%2)*(w+pad); y = pad + (i//2)*(h+title+pad)
            draw.text((x,y+5),label,fill='white')
            sheet.paste(img.convert('RGB'), (x,y+title))
        sheet.save(tmp / 'Madrid_OSM_VIIRS_comparativa.png')
        (tmp / 'Madrid_OSM_VIIRS_2021.json').write_text(json.dumps(meta, indent=2)+'\n',encoding='utf-8')
        for name in names:
            (tmp / name).replace(outdir / name)
    print(f'Salidas: {outdir}')
    print('T08: tres GeoTIFF generados y verificados. Pendiente evaluar matching y precision.')

if __name__ == '__main__':
    main()
