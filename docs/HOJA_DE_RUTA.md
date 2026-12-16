# Trabajo pendiente

Objetivo: geolocalizar y georreferenciar automáticamente fotografías nocturnas ISS de alta y media-alta resolución espacial, con una definición GSD consensuada con el tutor.

- **CONS001 — Completado:** congelar el código, sincronizar con GitHub y reproducir París byte a byte en Fénix ([evidencia](../reproducibilidad/VERIFICACION.md)).
- **CONS002 — Completado:** documentar ejecución, recuperación y dependencias; preparar y comprobar la instalación autónoma en otro equipo. La versión `v0.1.0` permanece inmutable.
- Validar Madrid 2 y París con CP independientes; confirmar la procedencia de los cinco CP de Madrid 1.
- Diseñar un corpus representativo de alta y media-alta resolución, incluyendo casos difíciles y fallos; separar desarrollo y evaluación por región/adquisición.
- Integrar el aprovisionamiento PBF con el coordinador y la descarga de fotografías NASA; presupuestos, cobertura y trazabilidad.
- Evaluar rendimiento por GSD, focal, inclinación, tipo de escena y referencias (OSM, VIIRS, SDGSAT); no optimizar exclusivamente el número de inliers.
- Investigar refinamiento local, optical flow, relieve/modelos alternativos y aprendizaje por refuerzo mediante validación independiente; adaptar a timelapses.

No se cambia el modelo científico al preparar esta versión. Los límites actuales (30 grados de inclinación supuesta, escala VIIRS 1–1.4, años VIIRS completos desde 2013, homografía, 10 m de rejilla) son hipótesis/controles de desarrollo, no garantías universales.

- **CONS003:** entorno reconstruido y regresión binaria exacta en Fénix. Instalador validado con --check. Pendiente prueba integral automatizada y en otro equipo.
