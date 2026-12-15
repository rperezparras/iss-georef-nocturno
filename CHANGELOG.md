# Historial de versiones

## v0.1.0 — congelación del prototipo INT007.3b

- Origen: cadena utilizada en Fénix el 4 de diciembre de 2026 para Madrid y París (versiones anteriores del coordinador en Madrid; v3 en París).
- TLE históricos, SGP4, cámara EXIF y envolvente orbital; búsqueda VIIRS multiescala con descargas por bloques; referencia OSM × VIIRS de 10 m; PBF local y mosaicos Geofabrik; SuperPoint + LightGlue, RANSAC y homografía; salida WGS84 por vecino más próximo.
- Se preservan los módulos de cálculo sin modificar sus algoritmos. Se añaden documentación, lanzador, inventario de versiones y comprobación de hashes.
- Resultados históricos: tres exportaciones funcionales; cinco CP en Madrid 1, RMSE provisional 29,66 m. Sin validación independiente completa ni evaluación sistemática de media-alta resolución.
- Se conserva el descargador NASA separado de la cadena validada. Su uso no implica que la búsqueda o descarga masiva hayan sido validadas.
