# ISS GeoRef · Descargador NASA EOL 0.1.0

Complemento CLI independiente para ISS GeoRef 0.85.22. No modifica el repositorio, no instala paquetes y no requiere CUDA. Utiliza `requests`, `Pillow`, `shapely` y, para verificar TIFF, `rasterio`, ya instalados en el entorno del usuario.

## Prueba inmediata sin clave

Desde el repositorio ya vinculado con el entorno de desarrollo, ejecuta:

```bash
cd ~/ISS_GeoRef_Automatico
source programas/iss-georef-desarrollo/.venv/bin/activate
python3 herramientas/descargar_iss_nasa.py --demo --salida ~/ISS_Datos/Madrid/prueba
```

El modo demo contiene tres identificadores reales de NASA: ISS026-E-26484, ISS026-E-26485 e ISS026-E-26494. Las fichas indican Madrid de noche, 200 mm y 4256 x 2913 píxeles. No se ha verificado la resolución espacial de estas tres fotos ni el solapamiento de cada par. No son un benchmark independiente: proceden de la misma pasada del 11 de febrero de 2011. `--solo-catalogo` permite generar los listados sin descargar.

## Búsqueda regional por API

Solicita la clave gratuita del servicio EOL a jsc-earthweb@mail.nasa.gov. Es distinta de las claves genéricas de api.nasa.gov. La documentación oficial es https://eol.jsc.nasa.gov/SearchPhotos/PhotosDatabaseAPI/ . El programa pide la clave sin mostrarla ni guardarla. También acepta la variable de entorno `NASA_EOL_API_KEY` si ya está configurada. No compartas la clave en el chat ni en Git.

```bash
python3 herramientas/descargar_iss_nasa.py --buscar --solo-catalogo
```

Los filtros predeterminados son: rectángulo W,S,E,N = -4.65,39.80,-2.95,41.20 (aproxima Madrid y alrededores, no el límite administrativo); GSD máxima 50 m/px en ambas direcciones; elevación solar en nadir <= -12 grados; nubosidad <=25%; JPEG de al menos 6 MP, no anotado ni recortado; fechas desde 2000-01-01. Solo misiones ISS y rollo digital E. El código consulta las tablas frames y nadir por separado, junto a mlcoord e images, y usa los vértices de la huella para comprobar la intersección con el rectángulo; cuando no hay huella válida conserva solo centros dentro del área. Un margen configurable de 2 grados permite recoger candidatos con centro fuera de Madrid. Fotografías de campo muy amplio con centro fuera de ese margen pueden escapar. No cubre imágenes sin coordenadas ML o sin GSD conocida. Los datos de localización NASA por ML son aproximados. Se usan bloques de cinco años y una pausa de un segundo entre consultas. Los metadatos pueden tener valores ausentes; el filtro de nubes excluye desconocidos salvo que se use `--incluir-nubes-desconocidas`. La focal es opcional y no se obtiene para nadir, para evitar perder registros por un inner join a camera.

Ejemplo más estricto (alta o muy alta resolución):

```bash
python3 herramientas/descargar_iss_nasa.py --buscar --res-max 15 --nubes-max 10 --solo-catalogo --salida ~/ISS_Datos/Madrid/alta
```

Reutilizar el catálogo sin clave y descargar las primeras 20 fotos (ordenadas por GSD máxima ascendente):

```bash
python3 herramientas/descargar_iss_nasa.py --catalogo ~/ISS_Datos/Madrid/catalogo.json --limite 20
```

Quita `--limite 20` para bajar todo el catálogo. Para evitar consultar de nuevo NASA, usa `--catalogo` al repetir. El programa conserva archivos existentes válidos y rechaza sobrescribir archivos inválidos. La transferencia parcial se reanuda si el servidor admite Range y proporciona ETag fuerte; de lo contrario reinicia ese archivo. Los catálogos se regeneran en cada ejecución: usa carpetas separadas para distintas búsquedas.

## Sin clave: IDs seleccionados por ti

Desde Explore Photos filtra Night y resolución, selecciona las fotos y copia los identificadores de las seleccionadas a un TXT. También puedes pasar un HTML de resultados guardado, siempre que contenga los IDs como texto (no interpreta filtros de una interfaz dinámica). El script deduplica IDs, pero no verifica los filtros en este modo.

```bash
python3 herramientas/descargar_iss_nasa.py --ids-archivo ~/Descargas/ids_madrid.txt --salida ~/ISS_Datos/Madrid/seleccion
```

O bien `--ids ISS026-E-26484 ISS026-E-26494`. Se usa el patrón de enlaces públicos ESC/large; en algunas fotos el nombre real puede diferir. Para esas fotos usa la API, que devuelve el enlace exacto.

## GeoTIFF de referencia

La API documentada consultada no proporciona un campo de URL GeoTIFF. El portal Explore Photos sí permite descargarlos mediante Controls > Save Type > geotiff. En cada ficha también puede aparecer una opción de GeoTIFF o paquete georreferenciado. No se presupone disponibilidad ni precisión de cada referencia. El CSV `referencias_pendientes.csv` incluye enlaces por foto al mapa y a la ficha. Guarda los TIFF rectificados directamente en `referencias/`. No uses un TIFF con solo GCP sin rectificar como si fuese una referencia ya rectificada.

Si obtienes enlaces HTTPS directos oficiales NASA a archivos `.tif` o `.tiff`, prepara un CSV separado `id,geotiff_url` (puedes copiar la plantilla). Usa:

```bash
python3 herramientas/descargar_iss_nasa.py --catalogo ~/ISS_Datos/Madrid/catalogo.json --geotiff-csv ~/Descargas/geotiff_enlaces.csv --limite 20
```

Los TIFF descargados por el script se comprueban con Rasterio (CRS y transformación no identidad). Los paquetes ZIP y los enlaces dinámicos no están soportados en esta versión. Si obtienes un ZIP de NASA, extráelo manualmente y selecciona el `warp.tif` de imagen (no el de incertidumbre). NASA explica los tipos en https://eol.jsc.nasa.gov/SearchPhotos/metadata/GeoreferencedFiles-GeoRef.htm .

## Archivos

- originales/: JPEG de tamaño máximo sin recomprimir.
- referencias/: GeoTIFF.
- resultados/: destino libre para ISS GeoRef.
- catalogo.csv y catalogo.json: metadatos y procedencia.
- huellas.geojson: huellas ML disponibles, para visualizar en QGIS (longitud/latitud WGS84).
- referencias_pendientes.csv: enlaces de revisión/descarga.
- descargas.jsonl: registro por archivo.

Clasificación propia: muy alta <5 m/px; alta 5–15; media >15–50 (categoría denominada media-alta en el objetivo actualizado del proyecto). La GSD es el máximo de las medias de los dos ejes publicadas por NASA; no garantiza que todos los píxeles tengan esa resolución.

## Validación y límites

Se ejecutaron 20 pruebas unitarias locales con respuestas HTTP simuladas y archivos JPEG y GeoTIFF sintéticos. Se comprobó también la ejecución real de `--demo --solo-catalogo`. El entorno de desarrollo no tiene acceso directo a NASA por red, ni una clave de la API: no se pudo probar la consulta ni una descarga remota real. El modo demo y la consulta regional deben validarse en tu ordenador. No se ha integrado todavía en la GUI ni se ha descubierto un servicio oficial documentado para descargar todos los GeoTIFF automáticamente. No se han modificado los archivos de ISS GeoRef.

Documentación y fichas consultadas:
- https://eol.jsc.nasa.gov/SearchPhotos/PhotosDatabaseAPI/
- https://eol.jsc.nasa.gov/ExplorePhotos/
- https://eol.jsc.nasa.gov/SearchPhotos/photo.pl?mission=ISS026&roll=E&frame=26484
- https://eol.jsc.nasa.gov/SearchPhotos/photo.pl?mission=ISS026&roll=E&frame=26485
- https://eol.jsc.nasa.gov/SearchPhotos/photo.pl?mission=ISS026&roll=E&frame=26494
