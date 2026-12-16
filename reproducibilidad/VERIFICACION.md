# Comprobaciones del paquete v0.1.0

Antes de la entrega:

- Coincidencia SHA256 de los 14 archivos de `scripts/` con los artefactos conservados de desarrollo; análisis sintáctico de todos los archivos Python y del lanzador Bash.
- Prueba del preparador en una copia temporal con la distribución original archivada y el parche INT002 aplicado realmente: comprobación de hashes, enlaces, respaldo fuente, commit, tag, exclusión de datos y rechazo de código modificado. Se simularon los probes CUDA/GDAL y la copia Git de LightGlue, no se ejecutó el algoritmo científico en esta prueba.
- CLI real del coordinador mediante `bash run.sh --help` en dicha copia.
- 20 pruebas unitarias del descargador NASA ejecutadas satisfactoriamente con respuestas simuladas y datos sintéticos.

Los módulos científicos se preservaron sin cambios. Las pruebas previas a la entrega no incluían inferencia real con CUDA ni acceso remoto NASA/GEE. Las comprobaciones posteriores en Fénix se registran a continuación.


## CONS001 — Regresión y comparación binaria de París

- Código congelado: `v0.1.0`, commit `650130326fcf4ae86206ac094e9f3049518613a1`.
- Preparación local del 15 de diciembre de 2026: SHA256 del código activo coincidente, respaldo privado local del motor, inventario del entorno, commit y etiqueta creados.
- Regresión del 15 de diciembre de 2026, fotografía NASA `ISS064-E-6345.JPG`, ejecutada en Fénix desde el nuevo repositorio:

```bash
bash run.sh datos/Paris/originales/ISS064-E-6345.JPG \
    --assume-utc --cache-only --osm-provider pbf \
    --max-candidates 3 --max-new-references 0
```

| Indicador | INT007.3b | v0.1.0 |
|---|---:|---:|
| Candidato VIIRS | 1 | 1 |
| NCC preliminar (redondeado) | 0.8136 | 0.8136 |
| Correspondencias | 1345 | 1345 |
| Inliers | 880 | 880 |
| Cobertura fuente (%) | 89.0254 | 89.0254 |
| RMSE interno (m) | 46.25643124814098 | 46.25643124814098 |
| Rotación | 225° | 225° |
| NCC final | 0.38443390452801335 | 0.38443390452801335 |
| SSIM | 0.13668895081679736 | 0.13668895081679736 |
| Nodos de rejilla válidos | 425 | 425 |
| Píxeles válidos | 9656108 | 9656108 |
| Dimensiones | 7014 × 4603 | 7014 × 4603 |
| CRS | EPSG:4326 | EPSG:4326 |

Comparación comunicada por el investigador el 16 de diciembre de 2026: `cmp -s` confirmó igualdad byte a byte; los dos archivos tienen el mismo SHA256:

```text
30fbbbfd0e8d2a22756f218ca853588627ee22f3f0d6902c932827ca861a1a2f
```

Rutas relativas al proyecto de datos:

- Original: `datos/localizacion/INT007_3b/20261204T152346Z/candidato_01/matching/georreferenciacion/registered_WGS84.tif`
- Regresión: `datos/localizacion/v0.1.0/ISS064-E-6345/20261215T163020Z/candidato_01/matching/georreferenciacion/registered_WGS84.tif`

Para repetir la comprobación sobre las dos salidas conservadas, desde el repositorio de Fénix:

```bash
sha256sum "datos/localizacion/INT007_3b/20261204T152346Z/candidato_01/matching/georreferenciacion/registered_WGS84.tif" "datos/localizacion/v0.1.0/ISS064-E-6345/20261215T163020Z/candidato_01/matching/georreferenciacion/registered_WGS84.tif"
cmp -s "datos/localizacion/INT007_3b/20261204T152346Z/candidato_01/matching/georreferenciacion/registered_WGS84.tif" "datos/localizacion/v0.1.0/ISS064-E-6345/20261215T163020Z/candidato_01/matching/georreferenciacion/registered_WGS84.tif" && echo "REPRODUCIBILIDAD BINARIA: EXACTA"
```

Resultado: CONS001 superado en Fénix con las referencias locales existentes. Los datos y productos originales no están almacenados en GitHub. Este resultado no demuestra reproducibilidad en otros equipos ni exactitud geográfica independiente: París mantiene `needs_review` y cero CP independientes. La instalación autónoma y la evaluación sobre imágenes nuevas siguen pendientes.

## CONS003 — 16 de diciembre de 2026

Entorno Python reconstruido desde cero en Fénix. Motor INT002 y pesos verificados. SuperPoint + LightGlue: 328 correspondencias, mediana 0 px. París: 880 inliers, RMSE interno 46.25643124814098 m. GeoTIFF idéntico byte a byte a CONS001 e INT007.3b, con el mismo SHA256. Ejecución: CONS003_3/20261216T163109Z. Instalador validado mediante --check. Pendientes instalación integral automatizada, otro hardware y validación geográfica independiente.
