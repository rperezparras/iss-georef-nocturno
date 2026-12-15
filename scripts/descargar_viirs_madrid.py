#!/usr/bin/env python3
"""EXP001: referencia VIIRS anual y cobertura en la rejilla nativa."""
import argparse
import json
import math
from pathlib import Path

import ee
import numpy as np
import requests
import rasterio
from rasterio.crs import CRS
from rasterio.io import MemoryFile
from rasterio.transform import Affine
from rasterio.warp import transform_bounds
from rasterio.windows import from_bounds

DATASET = "NOAA/VIIRS/DNB/MONTHLY_V1/VCMSLCFG"
PROJECT = "iss-georef-research-rpz"
BBOX = (-3.9, 40.2, -3.5, 40.6)  # oeste, sur, este, norte; Madrid piloto
YEAR = 2021
NODATA = -9999.0


def native_grid(projection, bbox=BBOX):
    crs = CRS.from_user_input(projection["crs"])
    affine = Affine(*projection["transform"])
    bounds = transform_bounds("EPSG:4326", crs, *bbox)
    win = from_bounds(*bounds, transform=affine)
    col, row = math.floor(win.col_off), math.floor(win.row_off)
    width = math.ceil(win.col_off + win.width) - col
    height = math.ceil(win.row_off + win.height) - row
    transform = affine * Affine.translation(col, row)
    if not (0 < width <= 10000 and 0 < height <= 10000):
        raise ValueError(f"Dimensiones no validas: {width} x {height}")
    return crs, transform, width, height


def read_download(content, grid):
    crs, transform, width, height = grid
    with MemoryFile(content) as mem, mem.open() as src:
        if (src.count, src.width, src.height) != (2, width, height):
            raise ValueError(f"GeoTIFF inesperado: {src.count} bandas, {src.width} x {src.height}")
        if src.crs != crs or not src.transform.almost_equals(transform, precision=1e-8):
            raise ValueError("La rejilla descargada no coincide con la solicitada")
        rad, cov = src.read().astype(np.float32)
    if not np.isfinite(cov).all() or np.any(cov < 0):
        raise ValueError("Cobertura de observaciones no valida")
    valid = (cov > 0) & np.isfinite(rad) & (rad != NODATA)
    if not valid.any():
        raise ValueError("No hay observaciones VIIRS validas")
    if np.any((cov > 0) & ~valid):
        raise ValueError("Radiancia ausente a pesar de cobertura positiva")
    rad[~valid] = NODATA
    return rad, cov, valid


def write_band(path, data, grid, nodata, label, units):
    crs, transform, width, height = grid
    tmp = path.with_suffix(".tmp.tif")
    try:
        with rasterio.open(tmp, "w", driver="GTiff", width=width,
                           height=height, count=1, dtype="float32",
                           crs=crs, transform=transform, nodata=nodata,
                           compress="deflate") as dst:
            dst.write(data, 1)
            dst.set_band_description(1, label)
            dst.update_tags(1, units=units)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--salida", type=Path, default=Path.home() / "ISS_GeoRef_Proyecto/datos/Madrid/referencias/VIIRS")
    parser.add_argument("--forzar", action="store_true", help="Regenerar las salidas de este script")
    args = parser.parse_args()
    out = args.salida.expanduser()
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / f"Madrid_VIIRS_{YEAR}{suffix}" for suffix in (".tif", "_observaciones.tif", ".json")]
    if not args.forzar and any(p.exists() for p in paths):
        raise SystemExit("Ya existe alguna salida. No se sobrescribe. Usa --forzar solo para regenerarla.")
    print("Conectando con Earth Engine...", flush=True)
    ee.Initialize(project=PROJECT)
    collection = ee.ImageCollection(DATASET).filterDate(f"{YEAR}-01-01", f"{YEAR+1}-01-01").sort("system:time_start")
    ids = collection.aggregate_array("system:index").getInfo()
    print(f"Meses disponibles: {len(ids)}", flush=True)
    if len(ids) != 12:
        raise ValueError(f"Se esperaban 12 meses, se encontraron {len(ids)}")
    projection = ee.Image(collection.first()).select("avg_rad").projection()
    grid = native_grid(projection.getInfo())
    crs, transform, width, height = grid

    def weighted(image):
        rad = image.select("avg_rad").toFloat()
        weight = image.select("cf_cvg").toFloat().updateMask(rad.mask()).unmask(0)
        return rad.multiply(weight).unmask(0).rename("weighted_rad").addBands(weight.rename("observations"))

    sums = collection.map(weighted).sum().setDefaultProjection(projection)
    cov = sums.select("observations")
    rad = sums.select("weighted_rad").divide(cov).updateMask(cov.gt(0)).unmask(NODATA).rename("radiance")
    image = rad.addBands(cov).toFloat()
    print(f"Descargando rejilla nativa: {width} x {height}, {crs}", flush=True)
    url = image.getDownloadURL({"crs": crs.to_string(), "crs_transform": list(transform)[:6],
                                "dimensions": [width, height], "format": "GEO_TIFF"})
    response = requests.get(url, timeout=(30, 180))
    response.raise_for_status()
    rad, cov, valid = read_download(response.content, grid)
    write_band(paths[0], rad, grid, NODATA, "Radiancia media anual ponderada", "nW cm-2 sr-1")
    write_band(paths[1], cov, grid, None, "Numero de observaciones sin nubes", "count")
    metadata = {"dataset": DATASET, "year": YEAR, "monthly_ids": ids, "bbox_wgs84": BBOX,
                "aggregation": "sum(avg_rad * cf_cvg) / sum(cf_cvg), valid radiance only",
                "crs": crs.to_string(), "transform": list(transform)[:6], "width": width, "height": height,
                "radiance_nodata": NODATA, "valid_pixels": int(valid.sum()),
                "total_pixels": int(valid.size), "radiance_min": float(rad[valid].min()),
                "radiance_max": float(rad[valid].max()), "radiance_median": float(np.median(rad[valid]))}
    temp = paths[2].with_suffix(".tmp.json")
    temp.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    temp.replace(paths[2])
    print(f"Pixeles validos: {valid.sum()} / {valid.size}")
    print(f"Radiancia min / mediana / max: {rad[valid].min():.3f} / {np.median(rad[valid]):.3f} / {rad[valid].max():.3f}")
    for p in paths:
        print(f"Guardado: {p} ({p.stat().st_size} bytes)")
    print("T06: descarga verificada. Falta revisar visualmente la referencia.")


if __name__ == "__main__":
    main()
