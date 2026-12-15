# Comprobaciones del paquete v0.1.0

Antes de la entrega:

- Coincidencia SHA256 de los 14 archivos de `scripts/` con los artefactos conservados de desarrollo; análisis sintáctico de todos los archivos Python y del lanzador Bash.
- Prueba del preparador en una copia temporal con la distribución original archivada y el parche INT002 aplicado realmente: comprobación de hashes, enlaces, respaldo fuente, commit, tag, exclusión de datos y rechazo de código modificado. Se simularon los probes CUDA/GDAL y la copia Git de LightGlue, no se ejecutó el algoritmo científico en esta prueba.
- CLI real del coordinador mediante `bash run.sh --help` en dicha copia.
- 20 pruebas unitarias del descargador NASA ejecutadas satisfactoriamente con respuestas simuladas y datos sintéticos.

Pendiente en Fénix: cotejar el código activo con estos hashes, confirmar versiones reales, repetir la georreferenciación de París desde el repositorio y comparar los informes. Los módulos científicos se preservan sin cambios; no se ha verificado aquí una inferencia real con CUDA, acceso remoto NASA o GEE ni instalación autónoma en otro equipo.
