#!/usr/bin/env python3
"""INT007.3b: Geofabrik provider supporting complete union of local extracts."""
import argparse
import math
from pathlib import Path
import subprocess
import sys

from generar_referencia_regional import CRS, grid_for
from generar_referencia_regional_v2 import exact_viirs, NoPBFCoverage
from osm_pbf_cobertura import prepare_local_raster


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bbox',nargs=4,type=float,required=True,metavar=('W','S','E','N'))
    p.add_argument('--year',type=int,required=True)
    p.add_argument('--res',type=float,default=10)
    p.add_argument('--crs')
    p.add_argument('--umbral',type=float,default=20)
    p.add_argument('--gee-project',default='iss-georef-research-rpz')
    p.add_argument('--cache',type=Path,default=Path.home()/'ISS_GeoRef_Proyecto/datos/referencias_regionales')
    p.add_argument('--osm-catalog',type=Path)
    p.add_argument('--osm-provider',choices=('auto','pbf','overpass'),default='auto')
    p.add_argument('--viirs-local',type=Path)
    p.add_argument('--comparar',type=Path)
    a=p.parse_args(argv)
    w,s,e,n=a.bbox
    from datetime import datetime,timezone
    if not (-180<w<e<180 and -80<=s<n<=84 and e-w<=6 and n-s<=6 and 1<=a.res<=1000 and math.isfinite(a.umbral) and a.umbral>=0 and 2013<=a.year<datetime.now(timezone.utc).year):
        p.error('Region, resolucion, umbral o anio fuera de limites INT004.')
    zone=min(60,max(1,int(math.floor(((w+e)/2+180)/6))+1))
    crs=CRS.from_user_input(a.crs or f'EPSG:{(32600 if (s+n)/2>=0 else 32700)+zone}')
    if not crs.is_projected or abs(crs.linear_units_factor[1]-1)>1e-10:
        p.error('CRS interno debe ser proyectado y metrico.')
    cache=a.cache.expanduser().resolve(); catalog=(a.osm_catalog or cache.parent/'OSM_PBF').expanduser().resolve()
    viirs=exact_viirs(a.viirs_local.expanduser().resolve(),a.bbox,a.year) if a.viirs_local else None
    osm=None
    if a.osm_provider!='overpass':
        if viirs is None:
            # Exact native VIIRS cache, distinct from the larger search raster.
            from localizar_viirs_orbital import viirs_cache
            viirs=viirs_cache(cache.parent/'viirs_regional',a.bbox,a.year,a.gee_project)
        tr,width,height,bounds=grid_for(viirs,crs,a.res)
        try:
            osm=prepare_local_raster(catalog,crs,tr,width,height,bounds)
        except NoPBFCoverage as exc:
            print('SIN COBERTURA PBF:',exc,flush=True)
            if a.osm_provider=='pbf': return 3
            print('PROVEEDOR OSM: Overpass (alternativa autorizada por modo auto)',flush=True)
    else:
        print('PROVEEDOR OSM: Overpass (seleccion explicita)',flush=True)
    cmd=[sys.executable,'-u',str(Path(__file__).with_name('generar_referencia_regional.py')),
         '--bbox',*map(str,a.bbox),'--year',str(a.year),'--res',str(a.res),'--crs',crs.to_string(),
         '--umbral',str(a.umbral),'--gee-project',a.gee_project,'--cache',str(cache)]
    if viirs is not None: cmd+=['--viirs-local',str(viirs)]
    if osm is not None: cmd+=['--osm-local',str(osm)]
    if a.comparar: cmd+=['--comparar',str(a.comparar.resolve())]
    return subprocess.run(cmd).returncode


if __name__=='__main__':
    sys.exit(main())
