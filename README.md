# ISS GeoRef Automático · v0.1.0

Prototipo de investigación para **geolocalizar y georreferenciar automáticamente fotografías nocturnas de la ISS de alta y media-alta resolución espacial**. Congelación del trabajo funcional INT007.3b (Madrid y París, diciembre de 2026). No es un modelo entrenado de nuevo: utiliza SuperPoint y LightGlue preentrenados, integrados en una cadena orbital y cartográfica.

**Estado de reproducibilidad:** regresión de París superada en Fénix, con GeoTIFF idéntico byte a byte al de INT007.3b. [Consultar evidencia y SHA256](reproducibilidad/VERIFICACION.md). El repositorio es público; el motor original y los datos no están incluidos. Reconstrucción independiente del entorno en Fénix superada con igualdad binaria exacta. Instalador disponible.

## Inicio rápido: equipo Fénix, instalación existente

No reinstales paquetes ni muevas el proyecto operativo. El repositorio conserva copias exactas de los módulos del algoritmo y reutiliza mediante enlaces locales el entorno y los datos de `~/ISS_GeoRef_Proyecto`. En Fénix, la preparación inicial ya se completó: pasa directamente a la prueba de regresión o a procesar una fotografía nueva. El comando siguiente se conserva únicamente para una primera preparación del paquete original sin Git; no debe ejecutarse sobre el repositorio actual ni sobre un clon.

```bash
cd ~/ISS_GeoRef_Automatico
~/ISS_GeoRef_Proyecto/programas/iss-georef-desarrollo/.venv/bin/python \
    instalar.py              # instalador CLI
  preparar_local.py --proyecto ~/ISS_GeoRef_Proyecto
```

Esta preparación se hace una vez: verifica SHA256 contra los scripts activos, comprueba el parche INT002 y CUDA, guarda un inventario del entorno, respalda localmente los paquetes fuente de ISS GeoRef y prepara el primer commit Git. Si la identidad Git no está configurada, deja los archivos preparados para commit. No publica nada ni toca el proyecto original. No ejecutarla de nuevo sobre un repositorio ya inicializado.

### Prueba de regresión: París, sin descargas geográficas

Desde el repositorio:

```bash
bash run.sh datos/Paris/originales/ISS064-E-6345.JPG \
    --assume-utc --cache-only --osm-provider pbf \
    --max-candidates 3 --max-new-references 0
```

El resultado esperado (referencia de la ejecución INT007.3b): candidato 1, NCC 0.8136, 880 inliers, cobertura fuente 89.03%, RMSE interno 46.26 m, GeoTIFF EPSG:4326. La regresión del 15 de diciembre de 2026 reprodujo exactamente estos indicadores y el GeoTIFF (véase [CONS001](reproducibilidad/VERIFICACION.md)). No se promete igualdad binaria con otra GPU o versiones. No hay CP independientes de París aún.

Para Madrid, que usa una referencia histórica procedente de Overpass, utilizar `--osm-provider auto` junto con `--cache-only` (sin consultas nuevas):

```bash
bash run.sh datos/Madrid/originales/ISS065-E-45334.JPG \
    --assume-utc --cache-only --osm-provider auto \
    --max-candidates 3 --max-new-references 0
```

### Procesar una fotografía nueva

JPEG original RGB con EXIF de captura, focal, resolución de plano focal y dimensiones compatibles con la geometría. Confirmar previamente el UTC. `--assume-utc` acepta EXIF sin zona horaria; usar `--capture-utc` con un timestamp explícito si procede. La cadena actual requiere un año VIIRS completo desde 2013.

```bash
bash run.sh /ruta/absoluta/ISSXXX-E-12345.JPG \
    --assume-utc --osm-provider pbf \
    --gee-project TU_PROYECTO_GEE \
    --max-candidates 3 --max-new-references 3
```

El proyecto GEE ha de estar autorizado y autenticado localmente; no se suben claves ni tokens. El programa puede consultar SatChecker (TLE) y Earth Engine (VIIRS). El modo `pbf` nunca consulta Overpass: necesita extractos locales compatibles. `auto` permite Overpass como alternativa si no hay cobertura PBF; `overpass` selecciona ese proveedor explícitamente. `--cache-only` bloquea nuevas descargas geográficas, no garantiza que PyTorch pueda cargar pesos preentrenados si faltan en su caché. Los pesos se descargan normalmente en el primer uso de LightGlue/SuperPoint; mantenerlos disponibles para pruebas sin conexión.

**Si falta cobertura PBF**, el informe conserva el ranking y el motivo `no_covering_pbf`. El aprovisionamiento sigue separado de la cadena. Tras el primer intento (que crea la caché VIIRS regional del candidato), ejecutar desde este repositorio:

```bash
programas/iss-georef-desarrollo/.venv/bin/python scripts/osm_pbf_cobertura.py \
    --root "$PWD" --ranking /ruta/al/run/localizacion_viirs/candidatos.json \
    --rank 1 --parent france --max-extra 3 --gee-project TU_PROYECTO_GEE
```

`france` es el identificador de ejemplo del padre en Geofabrik, no un prior de localización. Adaptarlo a la región que devuelva VIIRS. Esta orden puede descargar PBF adicionales y necesita la caché VIIRS exacta. Actualmente el catálogo se busca dentro del padre indicado; no se garantiza cobertura mundial. Volver a ejecutar el coordinador con los mismos parámetros y una salida nueva. Evitar ejecutar con `--cache-only` si todavía falta generar la referencia regional.

### Parámetros y salidas

`bash run.sh --help` muestra el CLI real. El lanzador añade `--root` automáticamente y, salvo que se especifique `--out`, escribe en `datos/localizacion/v0.1.0/<ID>/<UTC>/` dentro de los datos existentes. Cada ejecución crea una carpeta nueva. El archivo principal es `candidato_XX/matching/georreferenciacion/registered_WGS84.tif`. Se generan también `pipeline.json`, logs, `localizacion_viirs/candidatos.json`, el ajuste `report.json`, `report_INT003.json`, `observados_control.points` y `rejilla_derivada_NO_VALIDADA.points`. Los GCP derivados no son nuevas observaciones independientes; fuera de su envolvente de ajuste existe extrapolación. El GeoTIFF es RGB uint8, EPSG:4326, vecino más próximo, máscara interna; conserva muestras RGB decodificadas, no radiancia calibrada.

Códigos del coordinador: 0 = producto generado, estado `needs_review` (sin validación independiente); 2 = no se ha aceptado solución dentro del presupuesto; 1 = fallo técnico; 130 = interrumpido. Consultar `pipeline.json` y los logs. La selección es del primer candidato aceptado, no una comparación exhaustiva de todos. No confundir RMSE interno con exactitud geográfica.

## Estructura

```text
ISS_GeoRef_Automatico/
  README.md                 # esta guia
  CHANGELOG.md
  run.sh                    # entrada sencilla
  instalar.py              # instalador CLI
  preparar_local.py         # vinculacion con el entorno existente y Git
  scripts/                  # cadena congelada, incluida la dependencia INT002 (parche)
  herramientas/             # descargador NASA separado, documentacion y pruebas
  docs/                     # arquitectura, resultados, hoja de ruta
  reproducibilidad/         # SHA256, inventario del entorno y hashes del motor
  datos -> ...              # enlace local ignorado por Git
  programas -> ...          # enlace local ignorado por Git
```

Consultar [arquitectura](docs/ARQUITECTURA.md), [resultados](docs/RESULTADOS.md) y [hoja de ruta](docs/HOJA_DE_RUTA.md).

## GitHub: guardar la versión y sincronizar cambios

Repositorio público: https://github.com/rperezparras/iss-georef-nocturno. La rama `main` contiene el desarrollo y la documentación actualizados; la etiqueta `v0.1.0` conserva la versión científica congelada. El commit de referencia es `650130326fcf4ae86206ac094e9f3049518613a1`.

En Fénix, el remoto `origin` ya está configurado. Para comprobar y sincronizar las actualizaciones:

```bash
git status --short --branch
git pull --ff-only
git log -1 --oneline
```

Para trabajar con una copia nueva del repositorio público:

```bash
git clone https://github.com/rperezparras/iss-georef-nocturno.git
cd iss-georef-nocturno
# Mantener main para acceder al instalador.
```

Clonar solo recupera el código publicado; para ejecutar, véase la sección de recuperación y dependencias. Los tokens no se guardan en el repositorio ni se introducen en URLs.

Para cambios posteriores, trabajar en este repositorio, probarlos y registrar commits pequeños (`git diff`, `git add <archivos concretos>`, `git commit -m "Descripcion"`, `git push`). La etiqueta v0.1.0 no debe moverse: crear una versión nueva si cambia el código. Los módulos de `~/ISS_GeoRef_Proyecto/scripts` quedan intactos; no mantener dos copias en desarrollo simultáneamente. Los datos locales siguen compartidos. El archivo de hashes de la versión congelada no se debe alterar para ocultar cambios: generar uno nuevo al publicar otra versión.

No se versionan JPEG, TIFF, PBF, GeoPackages, resultados, `.venv`, modelos, cachés ni credenciales. `.gitignore` reduce accidentes; revisar siempre los archivos staged. El código completo del tutor no se incluye por no constar autorización de redistribución; tampoco se concede una licencia nueva sobre él. El repositorio es público, pero ello no implica una licencia automática de redistribución. El parche INT002 depende de la versión original y contiene fragmentos de contexto de integración; queda pendiente confirmar con Alejandro los permisos de redistribución del parche y la licencia del proyecto. Atribuir OSM a © OpenStreetMap contributors (ODbL), respetar los términos de las fuentes y licencias de dependencias.

## Instalación independiente

Requisitos: Linux x86_64, Python 3.12, GPU NVIDIA compatible con CUDA 12.8, Git, curl y ogr2ogr.

Desde un clon nuevo de main, con el respaldo autorizado del motor, su archivo .sha256 y los pesos preentrenados:

    python3 instalar.py --backup /ruta/motor.tar.gz --pesos /ruta/checkpoints

Comprobar la instalación:

    python3 instalar.py --check

Ejecutar:

    TORCH_HOME="$PWD/.local/torch" bash run.sh /ruta/foto.JPG --assume-utc

Restaurar las referencias geográficas o aprovisionarlas según las instrucciones anteriores. No se incluyen datos, credenciales, pesos ni el motor original.

CONS003: reconstrucción manual y regresión binaria exacta superadas en Fénix. Instalador comprobado con --check. Pendiente probar la instalación integral automatizada en un clon vacío y en otro equipo.

## Alcance actual

Tres imágenes procesadas satisfactoriamente (Madrid y París), todas de focal 400 mm, GSD teórico nadir ~6.8 m/píxel. La exactitud solo tiene una comprobación provisional de cinco CP para Madrid 1 (RMSE 29.66 m). Pendientes: validación independiente más extensa, media-alta resolución, inclinaciones y geografías distintas, automatización integral de PBF, refinamiento y timelapses. El algoritmo supone máximo 30° por defecto, no ortorrectifica con DEM y no garantiza georreferenciar cualquier fotografía. La arquitectura de SGP4/VIIRS, OSM × VIIRS, SuperPoint + LightGlue y homografía queda congelada en esta versión.
