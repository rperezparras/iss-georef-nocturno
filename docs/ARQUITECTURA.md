# Módulos de la versión congelada

| Archivo en scripts/ | Función |
|---|---|
| georreferenciar_iss_v3.py | Coordinador, EXIF/TLE, estados, selección del primer candidato aceptado y trazabilidad. |
| calcular_huella_orbital.py | Cámara y región orbital plausible. |
| localizar_viirs_orbital.py | Búsqueda 500 m, NCC, rotaciones 15 grados, escalas 1 / 1.1 / 1.25 / 1.4. |
| generar_referencia_regional.py | Generador base actualizado a descargas VIIRS por bloques. |
| generar_referencia_regional_v2.py | Funciones de verificación y rasterización PBF usadas por v3. |
| generar_referencia_regional_v3.py | Proveedor de mosaicos PBF y coordinación del generador base. |
| osm_pbf_cobertura.py | Selección de coberturas locales y aprovisionamiento explícito de extractos. |
| preparar_osm_pbf.py | Conversión GDAL, índice GeoPackage, extracción y rasterización. |
| descargar_viirs_madrid.py | Funciones de rejilla VIIRS nativa y escritura. |
| descargar_osm_madrid.py | Clases viales y rasterización OSM. |
| fusionar_osm_viirs_madrid.py | Fusión binaria T20 y utilidades. |
| localizar_lightglue_multiescala_v2.py | Tres recortes, orientaciones, SuperPoint/LightGlue CUDA y RANSAC. |
| exportar_proyectiva_wgs84.py | H sobre centros de píxel, GCP observados y derivados, GeoTIFF WGS84 vecino más próximo. |
| integrar_lightglue_iss_georef.py | Parche INT002, no necesario ejecutarlo en la instalación actual. |

El paquete de Alejandro (`iss-georef-main`, v0.85.22) y la copia parcheada (`iss-georef-desarrollo`, v0.85.22+lightglue.int002) son dependencias locales separadas. La copia de desarrollo es necesaria: el paquete reconstruido v0.1.1 y el original sin parche no son sustitutos compatibles. No se incluye el código completo del tutor en el repositorio. La copia exacta local de ambos paquetes se guarda fuera de GitHub. LightGlue es otra dependencia, fijada por el commit que se registra al preparar el repositorio.

Fuentes: NASA Gateway to Astronaut Photography of Earth; SatChecker/IAU (TLE); NOAA VIIRS DNB monthly VCMSLCFG desde Google Earth Engine, agregación anual ponderada por `cf_cvg`; OpenStreetMap contributors (ODbL), Geofabrik y Overpass. El ráster OSM × VIIRS a 10 m no es una medida de radiancia a 10 m. OSM es contemporáneo a su descarga y puede no coincidir con la fecha de captura.
