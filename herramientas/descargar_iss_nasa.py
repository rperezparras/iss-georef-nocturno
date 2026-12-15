#!/usr/bin/env python3
"""NASA Gateway to Astronaut Photography of Earth: catalogo y descarga ISS.
No modifica ISS GeoRef ni instala dependencias. Python >= 3.10.
"""
from __future__ import annotations

import argparse
import csv
import getpass
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urljoin, urlsplit

import requests
from PIL import Image
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from shapely.geometry import Polygon, box, mapping

VERSION = '0.1.0'
BASE = 'https://eol.jsc.nasa.gov/'
API = BASE + 'SearchPhotos/PhotosDatabaseAPI/PhotosDatabaseAPI.pl'
API_ALT = BASE + 'PhotosDatabaseAPI/PhotosDatabaseAPI.pl'
DOC = BASE + 'SearchPhotos/PhotosDatabaseAPI/'
BBOX_MADRID = (-4.65, 39.80, -2.95, 41.20)  # W,S,E,N; rectangulo, no limite administrativo
ID_RE = re.compile(r'ISS\d{3}-E-\d{1,8}', re.I)
ID_FULL = re.compile(r'ISS\d{3}-E-\d{1,8}', re.I)
SAMPLE = [
    ('ISS026-E-26484', '20110211', '231131', 0, 40.45, -3.61),
    ('ISS026-E-26485', '20110211', '231132', 0, 40.46, -3.63),
    ('ISS026-E-26494', '20110211', '231152', 10, 40.43, -3.67),
]
CORNER_NAMES = ('ul', 'ur', 'lr', 'll')
ML_FIELDS = ['lat','lon','orientation','resolution_long','resolution_short'] + [f'{p}_{c}' for p in CORNER_NAMES for c in ('lat','lon')]
IMAGE_FIELDS = ['mission','roll','frame','directory','filename','width','height','annotated','cropped','filesize']
CSV_FIELDS = ['id','fecha_utc','hora_utc','elevacion_solar_grados','nubes_pct','focal_mm','camara','lat','lon','res_long_m_px','res_short_m_px','res_max_m_px','clase','ancho','alto','bytes','fuente','jpeg_url','ficha_url','explore_url','geotiff_url']


def number(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError, OverflowError):
        return None


def integer(v):
    x = number(v)
    return int(x) if x is not None and x >= 0 and x.is_integer() else None


def ident(s):
    s = str(s).strip().upper()
    if not ID_FULL.fullmatch(s):
        raise ValueError(f'ID ISS no valido: {s}')
    m,r,f = s.split('-')
    return f'{m}-{r}-{int(f)}'


def photo_page(pid):
    m,r,f = ident(pid).split('-')
    return BASE + 'SearchPhotos/photo.pl?' + urlencode({'mission':m,'roll':r,'frame':f})


def explore_page(pid):
    return BASE + 'ExplorePhotos/?mrf=' + ident(pid)


def original_url(pid):
    return BASE + 'DatabaseImages/ESC/large/' + ident(pid).split('-')[0] + '/' + ident(pid) + '.JPG'


def nasa_url(u):
    parts = urlsplit(u)
    return parts.scheme == 'https' and parts.hostname in {'eol.jsc.nasa.gov','esrs.jsc.nasa.gov'} and parts.port in (None,443) and not parts.username and not parts.password


def image_url(directory, filename):
    # No aceptar rutas absolutas, rutas ascendentes ni nombres con barras.
    if not isinstance(directory,str) or not isinstance(filename,str):
        raise ValueError('Ruta de imagen ausente')
    dirs = directory.replace('\\','/').strip('/').split('/')
    if not dirs or any(p in ('','.','..') for p in dirs) or '/' in filename or '\\' in filename or filename in ('','.','..'):
        raise ValueError('Ruta de imagen no valida')
    return BASE + 'DatabaseImages/' + '/'.join(quote(p,safe='') for p in dirs+[filename])


def session():
    s = requests.Session()
    s.headers['User-Agent'] = 'ISS-GeoRef-NASA-downloader/0.1 (scientific image retrieval)'
    s.headers['Accept-Encoding'] = 'identity'
    retry = Retry(total=3, backoff_factor=1, status_forcelist=(429,500,502,503,504), allowed_methods=frozenset({'GET','POST'}), respect_retry_after_header=True, raise_on_status=False)
    s.mount('https://',HTTPAdapter(max_retries=retry))
    return s


def api_query(s,key,conditions,fields):
    data = {'query':'|'.join(str(x) for group in conditions for x in group), 'return':'|'.join(str(x) for group in fields for x in group),'key':key}
    # Los ejemplos y el encabezado de la documentacion muestran dos rutas.
    # Usar la segunda solamente si la primera no existe.
    for endpoint in (API,API_ALT):
        try:
            r = s.post(endpoint,data=data,timeout=(20,180),allow_redirects=False)
        except requests.RequestException as e:
            raise RuntimeError('Fallo de conexion a API NASA: '+type(e).__name__) from None
        if r.status_code == 404 and endpoint == API:
            continue
        if not r.ok or r.is_redirect:
            raise RuntimeError(f'API NASA HTTP {r.status_code}. Comprueba la clave y el servicio.')
        try:
            obj = r.json()
        except ValueError:
            raise RuntimeError('NASA no devolvio JSON. Comprueba la clave, la ruta y la disponibilidad de la API.') from None
        if not isinstance(obj,list) or any(not isinstance(row,dict) for row in obj):
            raise RuntimeError('Respuesta no reconocida de NASA; no se interpreta como catalogo vacio.')
        return obj
    raise RuntimeError('No se encontro la ruta de API NASA.')


def field(row, table, name):
    return row.get(f'{table}.{name}')


def footprint(row):
    pts = []
    for p in CORNER_NAMES:
        lat,lon = number(field(row,'mlcoord',p+'_lat')),number(field(row,'mlcoord',p+'_lon'))
        if lat is None or lon is None or not -90<=lat<=90 or not -180<=lon<=180:
            return None
        pts.append((lon,lat))
    # No interpretar una huella que atraviesa el antimeridiano como un poligono enorme.
    if max(x for x,y in pts)-min(x for x,y in pts)>180:
        return None
    p = Polygon(pts)
    return p if p.is_valid and p.area>0 else None


def record(row, table, bbox, max_res, min_res, max_cloud, sun_max, include_unknown_cloud, min_mp, min_focal=0):
    try:
        pid = ident('-'.join(str(field(row,'images',x)) for x in ('mission','roll','frame')))
        directory, filename = field(row,'images','directory'), field(row,'images','filename')
        if not isinstance(directory,str) or not directory.lower().startswith('esc/large/') or not isinstance(filename,str) or not filename.lower().endswith(('.jpg','.jpeg')):
            return None
        if any(str(field(row,'images',x)).upper() != 'N' for x in ('annotated','cropped')):
            return None
        w,h = integer(field(row,'images','width')),integer(field(row,'images','height'))
        if not w or not h or w*h < min_mp*1e6:
            return None
        r1,r2 = [number(field(row,'mlcoord',n)) for n in ('resolution_long','resolution_short')]
        if r1 is None or r2 is None or min(r1,r2)<=0 or not min_res<=max(r1,r2)<=max_res:
            return None
        cloud = number(field(row,table,'cldp'))
        if cloud is not None and not 0<=cloud<=100:
            cloud = None
        if cloud is None and not include_unknown_cloud or cloud is not None and cloud>max_cloud:
            return None
        sun = number(field(row,table,'elev'))
        if sun is None or not -90<=sun<=sun_max:
            return None
        focal = number(field(row,table,'fclt')) if table=='frames' else number(field(row,'camera','fclt'))
        if min_focal>0 and (focal is None or focal<min_focal):
            return None
        poly = footprint(row)
        lat,lon = number(field(row,'mlcoord','lat')),number(field(row,'mlcoord','lon'))
        if poly is None:
            # No se inventa huella. Conservar solo centros dentro del rectangulo.
            if lat is None or lon is None or not bbox[0]<=lon<=bbox[2] or not bbox[1]<=lat<=bbox[3]:
                return None
            spatial_match = 'centro ML; huella no valida/disponible'
        elif not poly.intersects(box(*bbox)):
            return None
        else:
            spatial_match = 'huella ML intersecta rectangulo'
        return dict(id=pid,fecha_utc=str(field(row,table,'pdate') or ''),hora_utc=str(field(row,table,'ptime') or '').zfill(6) if field(row,table,'ptime') is not None else '',elevacion_solar_grados=sun,nubes_pct=cloud,focal_mm=focal,camara=field(row,table,'camera') if table=='frames' else field(row,'camera','camera'),lat=lat,lon=lon,res_long_m_px=r1,res_short_m_px=r2,res_max_m_px=max(r1,r2),clase='muy alta' if max(r1,r2)<5 else 'alta' if max(r1,r2)<=15 else 'media' if max(r1,r2)<=50 else 'baja',ancho=w,alto=h,bytes=integer(field(row,'images','filesize')),fuente=table+' + mlcoord + images',coincidencia_geografica=spatial_match,footprint=mapping(poly) if poly is not None else None,jpeg_url=image_url(directory,filename),ficha_url=photo_page(pid),explore_url=explore_page(pid),geotiff_url=None)
    except (ValueError,TypeError,OverflowError):
        return None


def dedup(rows):
    best={}
    for r in rows:
        score=((r.get('ancho') or 0)*(r.get('alto') or 0),r.get('bytes') or 0,r.get('fuente','').startswith('frames'))
        old=best.get(r['id'])
        if old is None or score>old[0]:
            best[r['id']]=(score,r)
    return sorted((v[1] for v in best.values()),key=lambda r:(r.get('res_max_m_px') if r.get('res_max_m_px') is not None else float('inf'), -(int(r.get('fecha_utc') or 0) if str(r.get('fecha_utc') or '').isdigit() else 0),r['id']))


def date_chunks(start,end,years):
    a=date.fromisoformat(start); b=date.fromisoformat(end)
    if a>b: raise ValueError('Fecha inicial posterior a la final')
    while a<=b:
        last=min(b,date(min(9999,a.year+years-1),12,31))
        yield a.strftime('%Y%m%d'),last.strftime('%Y%m%d')
        if last==b: break
        a=date(last.year+1,1,1)


def search(s,key,args):
    w,so,e,n=args.bbox
    pad=args.margen
    bounds=(max(-180,w-pad),max(-90,so-pad),min(180,e+pad),min(90,n+pad))
    rows=[]
    for start,end in date_chunks(args.desde,args.hasta,args.anos_por_consulta):
        for table in ('frames','nadir'):
            conditions=[('images','mission','like','ISS*'),('images','roll','eq','E'),('images','directory','like','*large*'),('images','cropped','eq','N'),('images','annotated','eq','N'),(table,'pdate','ge',start),(table,'pdate','le',end),(table,'elev','le',args.sol_max),('mlcoord','lon','ge',bounds[0]),('mlcoord','lon','le',bounds[2]),('mlcoord','lat','ge',bounds[1]),('mlcoord','lat','le',bounds[3]),('mlcoord','resolution_long','gt',0),('mlcoord','resolution_short','gt',0),('mlcoord','resolution_long','le',args.res_max),('mlcoord','resolution_short','le',args.res_max)]
            # No hacer un inner join adicional a camera: perderia fotos no catalogadas.
            meta=['pdate','ptime','elev','cldp']+(['fclt','camera'] if table=='frames' else [])
            fields=[(table,f) for f in meta]+[('mlcoord',f) for f in ML_FIELDS]+[('images',f) for f in IMAGE_FIELDS]
            print(f'Consultando {table}: {start} - {end}...',flush=True)
            batch=api_query(s,key,conditions,fields)
            count=0
            for r in batch:
                item=record(r,table,args.bbox,args.res_max,args.res_min,args.nubes_max,args.sol_max,args.incluir_nubes_desconocidas,args.min_mp,args.focal_min)
                if item:
                    rows.append(item); count+=1
            print(f'  {len(batch)} filas recibidas; {count} candidatas',flush=True)
            time.sleep(args.pausa)
    return dedup(rows)


def from_ids(ids, demo=False):
    known={p:(d,t,c,lat,lon) for p,d,t,c,lat,lon in SAMPLE}
    rows=[]
    for p in sorted(set(ident(i) for i in ids)):
        r=dict(id=p,fuente='ficha NASA verificada; muestra Madrid' if demo else 'ID proporcionado; filtros regionales no comprobados',jpeg_url=original_url(p),ficha_url=photo_page(p),explore_url=explore_page(p),geotiff_url=None,clase='sin GSD comprobada',footprint=None)
        if p in known:
            d,t,c,lat,lon=known[p]
            r.update(fecha_utc=d,hora_utc=t,nubes_pct=c,lat=lat,lon=lon,focal_mm=200,elevacion_solar_grados=-58,ancho=4256,alto=2913,camara='Nikon D3S')
        rows.append(r)
    return rows


def atomic_json(path,obj):
    temp=path.with_name(path.name+'.tmp')
    temp.write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    temp.replace(path)


def save_catalog(root,rows,config):
    root.mkdir(parents=True,exist_ok=True)
    atomic_json(root/'catalogo.json',{'version':VERSION,'fecha_consulta_utc':datetime.now(timezone.utc).isoformat(),'origen':DOC,'configuracion':config,'fotos':rows})
    with (root/'catalogo.csv').open('w',encoding='utf-8',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=CSV_FIELDS+['coincidencia_geografica'],extrasaction='ignore'); wr.writeheader(); wr.writerows(rows)
    features=[]
    for r in rows:
        g=r.get('footprint')
        if g:
            features.append({'type':'Feature','geometry':g,'properties':{k:r.get(k) for k in ('id','fecha_utc','res_max_m_px','clase','nubes_pct','explore_url')}})
    atomic_json(root/'huellas.geojson',{'type':'FeatureCollection','features':features})
    with (root/'referencias_pendientes.csv').open('w',encoding='utf-8',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=['id','explore_url','ficha_url','geotiff_url'],extrasaction='ignore'); wr.writeheader(); wr.writerows(rows)
    print(f'Catalogo: {root / "catalogo.csv"} ({len(rows)} fotos)',flush=True)


def verify_jpeg(path,row):
    if not path.is_file() or path.stat().st_size<4:
        return False
    try:
        if row.get('bytes') and path.stat().st_size!=row['bytes']:
            return False
        with Image.open(path) as im:
            if im.format!='JPEG': return False
            if row.get('ancho') and row.get('alto') and im.size!=(row['ancho'],row['alto']): return False
            im.verify()
        # verify() no siempre detecta JPEG truncado: comprobar decodificacion.
        with Image.open(path) as im: im.load()
        return True
    except (OSError,ValueError,Image.DecompressionBombError):
        return False


def verify_tiff(path):
    try:
        import rasterio
        with rasterio.open(path) as ds:
            return ds.driver=='GTiff' and ds.width>0 and ds.height>0 and ds.crs is not None and not ds.transform.is_identity
    except Exception:
        return False


def download(s,url,dest,validator,expected_size=None):
    if not nasa_url(url): raise ValueError('Solo URLs HTTPS oficiales EOL/ESRS NASA')
    dest.parent.mkdir(parents=True,exist_ok=True)
    if validator(dest): return 'ya existente y verificado'
    if dest.exists():
        raise RuntimeError('Archivo existente no valido; revisalo o renombralo: '+dest.name)
    part=dest.with_name(dest.name+'.part')
    state=dest.with_name(dest.name+'.part.json')
    # Reanudar una transferencia solo si tenemos un validador HTTP fuerte (ETag).
    meta={}
    if part.exists() and state.exists():
        try: meta=json.loads(state.read_text(encoding='utf-8'))
        except (ValueError,OSError): pass
    offset=part.stat().st_size if part.exists() and meta.get('url')==url and meta.get('etag') and not str(meta['etag']).startswith('W/') else 0
    if offset and validator(part):
        part.replace(dest); state.unlink(missing_ok=True); return 'recuperado y verificado'
    headers={'Range':f'bytes={offset}-','If-Range':meta['etag']} if offset else {}
    # No seguir redirecciones fuera de los hosts NASA aprobados.
    target=url
    for _ in range(5):
        r=s.get(target,headers=headers,stream=True,timeout=(20,120),allow_redirects=False)
        if r.is_redirect:
            target=urljoin(target,r.headers.get('Location','')); r.close()
            if not nasa_url(target): raise RuntimeError('Redireccion fuera de NASA; no seguida')
            continue
        break
    else: raise RuntimeError('Demasiadas redirecciones')
    with r:
        if r.status_code==416 and offset:
            # Rango invalido: descartar el estado de reanudacion. Siguiente intento empieza desde cero.
            state.unlink(missing_ok=True)
            raise RuntimeError('Rango no disponible; repite para reiniciar este archivo')
        r.raise_for_status()
        if r.status_code not in (200,206): raise RuntimeError(f'HTTP inesperado {r.status_code}')
        content_type=r.headers.get('Content-Type','').lower()
        if 'text/html' in content_type or 'application/json' in content_type:
            raise RuntimeError('El servidor devolvio una pagina, no una imagen')
        append=False
        total=None
        if r.status_code==206:
            match=re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',r.headers.get('Content-Range',''))
            if not offset or not match or int(match[1])!=offset or r.headers.get('ETag')!=meta.get('etag'):
                state.unlink(missing_ok=True)
                raise RuntimeError('Respuesta parcial no verificable; repite la descarga')
            total=int(match[3]); append=True
        else:
            total=integer(r.headers.get('Content-Length'))
        atomic_json(state,{'url':url,'etag':r.headers.get('ETag')})
        with part.open('ab' if append else 'wb') as f:
            for chunk in r.iter_content(chunk_size=1024*1024):
                if chunk: f.write(chunk)
        if total is not None and part.stat().st_size!=total:
            raise RuntimeError('Descarga incompleta; se conserva .part')
        if expected_size and part.stat().st_size!=expected_size:
            state.unlink(missing_ok=True)
            raise RuntimeError('Tamano distinto al registrado por NASA; revisa catalogo')
        if not validator(part):
            state.unlink(missing_ok=True)
            raise RuntimeError('Imagen no valida o dimensiones/CRS incorrectos; se conserva .part')
        part.replace(dest); state.unlink(missing_ok=True)
        return 'descargado y verificado'


def load_catalog(path):
    obj=json.loads(path.read_text(encoding='utf-8'))
    rows=obj['fotos']
    if not isinstance(rows,list): raise ValueError('Catalogo JSON no valido')
    for r in rows:
        r['id']=ident(r['id'])
        if not nasa_url(r['jpeg_url']): raise ValueError('URL JPEG no oficial en catalogo')
    return dedup(rows),obj.get('configuracion',{})


def merge_geotiff_links(rows,path):
    if path:
        with path.expanduser().open(encoding='utf-8-sig',newline='') as f:
            links={ident(r['id']):str(r.get('geotiff_url') or '').strip() for r in csv.DictReader(f) if r.get('id')}
        for r in rows:
            u=links.get(r['id'])
            if u:
                r['geotiff_url']=u
    for r in rows:
        u=r.get('geotiff_url')
        if u and (not nasa_url(u) or not urlsplit(u).path.lower().endswith(('.tif','.tiff'))):
            raise ValueError('GeoTIFF: se requiere enlace HTTPS directo NASA terminado en .tif o .tiff; no ZIP ni pagina')


def download_rows(s,root,rows,args):
    root.mkdir(parents=True,exist_ok=True)
    (root/'originales').mkdir(exist_ok=True); (root/'referencias').mkdir(exist_ok=True); (root/'resultados').mkdir(exist_ok=True)
    failures=0
    selected=rows[:args.limite] if args.limite else rows
    with (root/'descargas.jsonl').open('a',encoding='utf-8') as log:
        for i,r in enumerate(selected,1):
            pid=r['id']
            tasks=[('jpeg',r['jpeg_url'],root/'originales'/f'{pid}.JPG',lambda p:verify_jpeg(p,r),r.get('bytes'))]
            if r.get('geotiff_url'):
                tasks.append(('geotiff',r['geotiff_url'],root/'referencias'/f'{pid}.tif',verify_tiff,None))
            for kind,url,dest,check,size in tasks:
                print(f'[{i}/{len(selected)}] {pid} {kind}...',flush=True)
                try:
                    result=download(s,url,dest,check,size)
                except (requests.RequestException,RuntimeError,ValueError,OSError) as exc:
                    failures+=1; result='ERROR: '+str(exc)
                print('  '+result,flush=True)
                log.write(json.dumps({'fecha_utc':datetime.now(timezone.utc).isoformat(),'id':pid,'tipo':kind,'ruta':str(dest),'resultado':result},ensure_ascii=False)+'\n'); log.flush()
                time.sleep(args.pausa)
    print(f'Fin. {len(selected)} fotos en el lote, {failures} errores de archivo. Repite el comando para recuperar pendientes.',flush=True)
    return 1 if failures else 0


def make_parser():
    p=argparse.ArgumentParser(description='Descarga de fotografia nocturna ISS NASA. No instala ni modifica ISS GeoRef.')
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--demo',action='store_true',help='3 fotos de Madrid identificadas en NASA; sin clave, sin GSD verificada')
    mode.add_argument('--buscar',action='store_true',help='Consulta regional API oficial; requiere NASA_EOL_API_KEY')
    mode.add_argument('--ids',nargs='+',help='IDs ISS manuales, sin clave')
    mode.add_argument('--ids-archivo',type=Path,help='Extraer IDs ISS de un TXT o HTML guardado desde NASA; sin clave')
    mode.add_argument('--catalogo',type=Path,help='Reutilizar catalogo.json sin consultar API')
    p.add_argument('--salida',type=Path,default=Path.home()/'ISS_Datos'/'Madrid')
    p.add_argument('--bbox',type=float,nargs=4,default=BBOX_MADRID,metavar=('OESTE','SUR','ESTE','NORTE'))
    p.add_argument('--margen',type=float,default=2,help='Margen de busqueda por centro ML, grados; luego interseccion exacta con bbox')
    p.add_argument('--desde',default='2000-01-01'); p.add_argument('--hasta',default=date.today().isoformat())
    p.add_argument('--res-min',type=float,default=0); p.add_argument('--res-max',type=float,default=50,help='Maximo de las dos GSD NASA (m/px)')
    p.add_argument('--nubes-max',type=float,default=25); p.add_argument('--incluir-nubes-desconocidas',action='store_true')
    p.add_argument('--sol-max',type=float,default=-12,help='Elevacion solar maxima, grados, en nadir (no necesariamente centro de foto)')
    p.add_argument('--min-mp',type=float,default=6); p.add_argument('--focal-min',type=float,default=0,help='Focal minima; si >0 excluye focal desconocida (incluye nadir sin datos camera)')
    p.add_argument('--anos-por-consulta',type=int,default=5); p.add_argument('--pausa',type=float,default=1)
    p.add_argument('--limite',type=int,default=0,help='Maximo de fotos a descargar (0=todas). No limita el catalogo.')
    p.add_argument('--solo-catalogo',action='store_true',help='No descargar imagenes')
    p.add_argument('--geotiff-csv',type=Path,help='CSV id,geotiff_url con enlaces TIFF directos obtenidos de NASA; opcional')
    p.add_argument('--version',action='version',version=VERSION)
    return p


def main(argv=None):
    p=make_parser(); args=p.parse_args(argv)
    w,s,e,n=args.bbox
    if not (-180<=w<e<=180 and -90<=s<n<=90 and e-w<180): p.error('bbox no valido (sin cruce del antimeridiano)')
    if not (0<=args.res_min<=args.res_max and args.res_max>0 and 0<=args.nubes_max<=100 and -90<=args.sol_max<=0 and args.min_mp>=0 and args.focal_min>=0 and 0<=args.margen<=30 and args.limite>=0 and 1<=args.anos_por_consulta<=20 and args.pausa>=0): p.error('Filtros fuera de rango')
    root=args.salida.expanduser().resolve()
    try:
        with session() as net:
            if args.buscar:
                key=os.environ.get('NASA_EOL_API_KEY','').strip()
                if not key and sys.stdin.isatty(): key=getpass.getpass('Clave API EOL NASA (no se mostrara ni guardara): ').strip()
                if not key: raise RuntimeError('Se necesita clave EOL NASA. Solicitala a jsc-earthweb@mail.nasa.gov. Usa --demo sin clave.')
                rows=search(net,key,args)
                cfg={k:getattr(args,k) for k in ('bbox','margen','desde','hasta','res_min','res_max','nubes_max','incluir_nubes_desconocidas','sol_max','min_mp','focal_min','anos_por_consulta')}; cfg['modo']='API'
            elif args.catalogo:
                rows,cfg=load_catalog(args.catalogo.expanduser())
            else:
                ids=[p[0] for p in SAMPLE] if args.demo else args.ids if args.ids else ID_RE.findall(args.ids_archivo.read_text(encoding='utf-8',errors='replace'))
                if not ids: raise RuntimeError('No se han encontrado IDs ISS')
                rows=from_ids(ids,args.demo); cfg={'modo':'demo' if args.demo else 'IDs manuales','filtros_regionales_aplicados':False}
                print('Modo sin clave: no se comprueba GSD ni se aplican filtros regionales automaticamente.',flush=True)
            merge_geotiff_links(rows,args.geotiff_csv)
            save_catalog(root,rows,cfg)
            if not rows: print('Sin coincidencias. No implica que no existan otras fotos sin huella/GSD en NASA.'); return 0
            if args.solo_catalogo: return 0
            return download_rows(net,root,rows,args)
    except KeyboardInterrupt:
        print('\nInterrumpido. Puedes repetir el comando; los archivos completos verificados se conservan.',file=sys.stderr); return 130
    except (RuntimeError,ValueError,OSError,KeyError,TypeError,requests.RequestException) as exc:
        print('ERROR: '+str(exc),file=sys.stderr); return 1


if __name__=='__main__':
    raise SystemExit(main())
