# Resultados anteriores a la congelación

Datos comunicados por el investigador en las salidas de Fénix. No se incluyen imágenes, referencias ni informes originales completos en Git. Las rutas son relativas al proyecto de datos.

| Foto | Región | Fecha UTC | Ranking VIIRS | NCC | Inliers | Cobertura fuente (%) | RMSE interno (m) | RMSE CP (m) |
|---|---|---|---:|---:|---:|---:|---:|---:|
| ISS065-E-45334 | Madrid | 2021-05-13 | 1 | 0.7798 | 1253 | 88.15 | 46.81 | 29.66 (provisional) |
| ISS065-E-203751 | Madrid | 2021-07-24 | 1 | 0.6496 | 1421 | 88.93 | 43.92 | pendiente |
| ISS064-E-6345 | París | 2020-11-25 | 1 | 0.8136 | 880 | 89.03 | 46.26 | pendiente |

- Madrid 1: `datos/localizacion/INT007_1/20261204T131258Z/` (coordinador v1; reprodujo INT006.2b).
- Madrid 2: `datos/localizacion/INT006_3b/20261204T130140Z/` (matcher v2).
- París: `datos/localizacion/INT007_3b/20261204T152346Z/` (coordinador v3, mosaico PBF; referencia `cb7aec3a99a86ee464bb`).
- Validación Madrid 1: `datos/Madrid/validacion/VAL002/20261204T125214Z/comparacion_CP.csv`. Cinco CP manuales no usados para ajustar H. Pendiente confirmar procedencia y geometría original del JPEG. El RMSE interno no equivale al error geográfico.
- Referencia de Zaragoza PBF: `datos/referencias_regionales/83605f51f396698cffab/`. Jaccard OSM × VIIRS frente a Overpass 0.9999593782, nueve píxeles de diferencia; generación con índice y VIIRS locales 0.987 s, recuperación 0.507 s. No incluyen descarga inicial.

Todas las fotografías tienen focal 400 mm y GSD teórico en nadir cercano a 6.8 m/píxel. No se ha demostrado una tasa de éxito poblacional ni rendimiento a media-alta resolución. No hay validación independiente de Madrid 2 ni París. El estado de salida es `needs_review`.

## Regresión de la versión congelada

La ejecución de París desde el repositorio `v0.1.0` reprodujo los indicadores y el GeoTIFF original byte a byte. Véase [CONS001: comprobaciones y SHA256](../reproducibilidad/VERIFICACION.md). No se trata de una nueva imagen de evaluación ni de una validación geográfica independiente.
