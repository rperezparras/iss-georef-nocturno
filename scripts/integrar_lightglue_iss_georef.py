#!/usr/bin/env python3
"""INT002: patch ONLY the existing iss-georef-desarrollo copy of 0.85.22.
No dependencies installed, no changes to the original or shared virtualenv.
The auto CLI gets a new method; GUI, agents, refine, batch and warp geometry
are unchanged. Requires exact SHA256 of the audited source files.
"""
import argparse
import hashlib
import json
from pathlib import Path
import os
import shutil
import tempfile

BASE_HASHES = {'iss_georef/core.py': '8592908ba4700c2d23bd107defdeb2fb4db74b4e7474c81eea2d1a6552caaa08', 'iss_georef/cli.py': 'a2ac4c69112c2830bc48b1b1533bb18bbb952d369bdda4324bbd892aa3d775bb', 'iss_georef/__init__.py': 'ef5c0b0500b4d00245db9019d87eb09371e78cb49ad17d59564a6bfe7accb258', 'pyproject.toml': 'f5b09ef7ac72cc79bbd8c9d0f5ab00a28baaadfc8a9b9ca9dc996728f936392b'}
VERSION = '0.85.22+lightglue.int002'
RUNTIME_PATH = 'iss_georef/lightglue_runtime.py'
MANIFEST = 'INT002_manifest.json'
BACKUP = '.int002_backup'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replace_once(text, old, new):
    if text.count(old)!=1:
        raise ValueError('No se encuentra una unica coincidencia de parche: '+repr(old[:100]))
    return text.replace(old,new,1)


def checked_file(root, name):
    path=root/name
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
        raise ValueError('Archivo ausente o no local: '+str(path))
    return path


def verify_base(root):
    for name,expected in BASE_HASHES.items():
        path=checked_file(root,name)
        actual=digest(path)
        if actual!=expected:
            raise ValueError(f'{path} difiere del ZIP auditado ({actual[:12]}). No se aplica el parche.')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--proyecto',type=Path,default=Path.home()/'ISS_GeoRef_Proyecto')
    args=ap.parse_args()
    root=args.proyecto.expanduser().resolve()/'programas'
    original=root/'iss-georef-main';target=root/'iss-georef-desarrollo'
    if target.is_symlink() or not target.is_dir() or target.resolve()==original.resolve():
        raise SystemExit('Se requiere la copia independiente iss-georef-desarrollo ya creada.')
    original=original.resolve();target=target.resolve()
    if not (target/'iss_georef').is_dir() or (target/'iss_georef').is_symlink():
        raise SystemExit('La carpeta del paquete de desarrollo no es local.')
    verify_base(original)
    if (target/MANIFEST).is_file():
        m=json.loads((target/MANIFEST).read_text(encoding='utf-8'))
        if m.get('development_version')==VERSION and set(m.get('patched_sha256',{}))==set(BASE_HASHES)|{RUNTIME_PATH} and all(digest(checked_file(target,n))==h for n,h in m['patched_sha256'].items()):
            print('INT002 ya aplicado y verificado. No se modifica nada.');return
        raise SystemExit('Manifiesto existente incompatible. No se sobrescribe.')
    if any((target/n).exists() or (target/n).is_symlink() for n in (RUNTIME_PATH,BACKUP,MANIFEST)):
        raise SystemExit('Ya existen archivos INT002. No se sobrescribe una instalacion parcial.')
    verify_base(target)
    print('Original y desarrollo: SHA256 de cuatro archivos base verificados.')
    with tempfile.TemporaryDirectory(prefix='.int002_',dir=target) as td:
        stage=Path(td)
        for name in BASE_HASHES:
            dst=stage/name;dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(target/name,dst)
        core=stage/'iss_georef/core.py';cli=stage/'iss_georef/cli.py'
        text=core.read_text(encoding='utf-8')
        old="def automatic(src,ref,method='sift',model='homography',limit=1600,device='auto',threshold=4,progress=lambda s:None):\n"
        text=replace_once(text,old,old+"    if method=='superpoint_lightglue':\n        from .lightglue_runtime import automatic_points\n        return automatic_points(src,ref,model,limit,device,threshold,progress)\n")
        text=replace_once(text,"    exported_points=points\n", "    if hasattr(src,'lightglue_report'):\n        report['lightglue_matching']=src.lightglue_report\n    exported_points=points\n")
        core.write_text(text,encoding='utf-8')
        text=cli.read_text(encoding='utf-8')
        old="            q.add_argument('--method',choices=['sift','orb','brisk','loftr','superpoint_superglue'],default='sift')"
        text=replace_once(text,old,"            q.add_argument('--method',choices=['sift','orb','brisk','loftr','superpoint_superglue','superpoint_lightglue'],default='sift')")
        old="        points=load_points(args.points) if args.command=='warp' else automatic(src,ref,args.method,args.model,args.max_size,args.device,args.threshold)\n"
        text=replace_once(text,old,"        if args.command=='auto' and args.method=='superpoint_lightglue':\n            points=automatic(src,ref,args.method,args.model,args.max_size,args.device,args.threshold,progress=lambda s:print(s,flush=True))\n        else:\n    "+old)
        old="        result=export(src,ref,points,args.out,args.model,args.output_scale,args.tps_smoothing,args.tps_duplicate_radius)\n        print(json.dumps(result,indent=2))\n"
        text=replace_once(text,old,"        result=export(src,ref,points,args.out,args.model,args.output_scale,args.tps_smoothing,args.tps_duplicate_radius)\n        if args.command=='auto' and args.method=='superpoint_lightglue':\n            keys=('status','fit_count','fit_rmse_m','fit_hull_source_fraction','check_count','ncc','ssim','output_crs','warnings','lightglue_matching')\n            print(json.dumps({key:result.get(key) for key in keys},indent=2))\n        else:\n            print(json.dumps(result,indent=2))\n")
        cli.write_text(text,encoding='utf-8')
        init=stage/'iss_georef/__init__.py'
        init.write_text(replace_once(init.read_text(encoding='utf-8'),'__version__ = "0.85.22"',f'__version__ = "{VERSION}"'),encoding='utf-8')
        pyproject=stage/'pyproject.toml'
        pyproject.write_text(replace_once(pyproject.read_text(encoding='utf-8'),'version = "0.85.22"',f'version = "{VERSION}"'),encoding='utf-8')
        runtime=stage/'iss_georef/lightglue_runtime.py';runtime.write_text(RUNTIME,encoding='utf-8')
        for path in (core,cli,init,runtime):compile(path.read_text(encoding='utf-8'),str(path),'exec')
        manifest=dict(base_version='0.85.22',development_version=VERSION,original=str(original),development=str(target),base_sha256=BASE_HASHES,
                      patched_sha256={str(p.relative_to(stage)):digest(p) for p in (core,cli,init,pyproject,runtime)},
                      scope='auto CLI only; existing export in reference CRS; GUI, agents, refine and batch unchanged')
        (stage/MANIFEST).write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
        verify_base(original);verify_base(target)
        backup=target/BACKUP
        backup.mkdir()
        for name in BASE_HASHES:
            dst=backup/name;dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(target/name,dst)
        changed=[]
        try:
            for name in (*BASE_HASHES,RUNTIME_PATH,MANIFEST):
                os.replace(stage/name,target/name);changed.append(name)
            verify_base(original)
            for name,h in manifest['patched_sha256'].items():
                if digest(target/name)!=h:raise RuntimeError('Fallo de verificacion: '+name)
        except BaseException:
            for name in reversed(changed):
                if name in BASE_HASHES:shutil.copy2(backup/name,target/name)
                else:(target/name).unlink(missing_ok=True)
            raise
    print('INT002 aplicado:',target)
    print('Original conservado:',original)
    print('Version local:',VERSION)
    print('Copia de los archivos anteriores:',backup)


RUNTIME = '"""INT002: SuperPoint + LightGlue, native pixel centres and projected reference.\nInitial full-frame, four-quarter-turn search. No synthetic check points.\n"""\nimport numpy as np\nimport cv2\n\nMETHOD = \'superpoint_lightglue\'\nMIN_INLIERS = 20\nMIN_HULL = .02\nMAX_KEYPOINTS = 4096\n\n\ndef resize(a, limit):\n    h, w = a.shape\n    scale = min(1., limit / max(h, w))\n    return cv2.resize(a, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA)\n\n\ndef scale_points(p, old, new):\n    return (np.asarray(p, np.float64)+.5)*np.array(new[::-1])/np.array(old[::-1])-.5\n\n\ndef unrotate(p, k, shape):\n    h, w = shape\n    x, y = p.T\n    return np.column_stack(((x,y),(w-1-y,x),(w-1-x,h-1-y),(y,h-1-x))[k])\n\n\ndef inside_mask(p, mask):\n    h,w=mask.shape\n    finite=np.isfinite(p).all(axis=1)\n    inside=finite & (p[:,0]>=-.5)&(p[:,0]<w-.5)&(p[:,1]>=-.5)&(p[:,1]<h-.5)\n    keep=np.zeros(len(p),bool)\n    xy=np.floor(p[inside]+.5).astype(int)\n    keep[inside]=mask[xy[:,1],xy[:,0]]\n    return keep\n\n\ndef hull(p, shape):\n    return float(cv2.contourArea(cv2.convexHull(p.astype(np.float32)))/(shape[0]*shape[1])) if len(p)>=3 else 0.\n\n\ndef safe_homography(H, shape):\n    if H is None or H.shape!=(3,3) or not np.isfinite(H).all() or np.linalg.matrix_rank(H)!=3:\n        return False\n    h,w=shape\n    corners=np.array([[-.5,-.5,1.],[w-.5,-.5,1.],[w-.5,h-.5,1.],[-.5,h-.5,1.]])\n    z=corners@H[2]\n    return bool((np.all(z>0) or np.all(z<0)) and np.min(np.abs(z))>1e-8*np.max(np.abs(z)))\n\n\ndef photo_preview(src, limit):\n    # Match the experimental JPEG decoder, with EXIF rotations disabled.\n    raw=cv2.imread(src.path,cv2.IMREAD_GRAYSCALE|cv2.IMREAD_IGNORE_ORIENTATION)\n    if raw is None or raw.shape!=(src.h,src.w) or raw.dtype!=np.uint8:\n        raise ValueError(\'INT002 requiere una fotografia JPEG/imagen uint8 legible en su geometria original.\')\n    if not src.mask.any():raise ValueError(\'Fotografia sin datos validos.\')\n    a=resize(np.where(src.mask,raw,0),limit).astype(np.float32)\n    lo,hi=np.percentile(a,[1,99.5])\n    if hi<=lo:lo,hi=float(a.min()),float(a.max())\n    if hi<=lo:raise ValueError(\'Fotografia sin contraste.\')\n    return np.clip((a-lo)/(hi-lo),0,1).astype(np.float32)\n\n\ndef reference_preview(ref,limit):\n    # For INT002 use OSM and normalized monochrome synthetic references only.\n    if len(ref.data)!=1 or not ref.mask.any():\n        raise ValueError(\'INT002 requiere una referencia monobanda con datos validos.\')\n    band=ref.data[0]\n    values=band[ref.mask]\n    if not np.isfinite(values).all() or values.min()<0 or values.max()>1:\n        raise ValueError(\'INT002 requiere intensidades de referencia normalizadas en [0,1].\')\n    a=resize(np.where(ref.mask,band,0).astype(np.float32),limit)\n    if a.max()<=a.min():raise ValueError(\'Referencia sin contraste.\')\n    return np.clip(a,0,1)**.55\n\n\nclass Backend:\n    def __init__(self, device):\n        import torch\n        from lightglue import SuperPoint, LightGlue\n        from lightglue.utils import rbd\n        self.torch,self.rbd=torch,rbd\n        if device==\'auto\':device=\'cuda\' if torch.cuda.is_available() else \'cpu\'\n        if device==\'cuda\' and not torch.cuda.is_available():raise RuntimeError(\'CUDA no disponible; no se cambia a CPU.\')\n        self.device=device\n        self.extractor=SuperPoint(max_num_keypoints=MAX_KEYPOINTS).eval().to(device)\n        self.matcher=LightGlue(features=\'superpoint\').eval().to(device)\n\n    def extract(self, image):\n        x=self.torch.from_numpy(np.ascontiguousarray(image,dtype=np.float32)).unsqueeze(0).to(self.device)\n        with self.torch.inference_mode():return self.extractor.extract(x,resize=None)\n\n    def match(self, f0,f1):\n        with self.torch.inference_mode():r=self.matcher({\'image0\':f0,\'image1\':f1})\n        z0,z1,z=self.rbd(f0),self.rbd(f1),self.rbd(r)\n        ids=z[\'matches\']\n        return (z0[\'keypoints\'][ids[:,0]].detach().cpu().numpy(),\n                z1[\'keypoints\'][ids[:,1]].detach().cpu().numpy(),z[\'scores\'].detach().cpu().numpy())\n\n\ndef search(a,b,source_mask,reference_mask,threshold,backend,progress):\n    ss,rs=source_mask.shape,reference_mask.shape\n    f1=backend.extract(b)\n    f0=backend.extract(a)\n    cp,cq,_=backend.match(f0,f0)\n    control_median=float(np.median(np.linalg.norm(cp-cq,axis=1))) if len(cp) else None\n    if len(cp)<MIN_INLIERS or control_median is None or not np.isfinite(control_median) or control_median>1.:\n        raise ValueError(\'Control positivo LightGlue insuficiente.\')\n    progress(\'Control ISS consigo misma: %d matches | mediana %.3f px\'%(len(cp),control_median))\n    best=None;trials=[]\n    for k in range(4):\n        im=np.ascontiguousarray(np.rot90(a,k))\n        p,q,c=backend.match(f0 if k==0 else backend.extract(im),f1)\n        p=scale_points(unrotate(np.asarray(p).reshape(-1,2),k,a.shape),a.shape,ss)\n        q=scale_points(np.asarray(q).reshape(-1,2),b.shape,rs)\n        c=np.asarray(c).reshape(-1)\n        valid=inside_mask(p,source_mask)&inside_mask(q,reference_mask)&np.isfinite(c)\n        p,q,c=p[valid],q[valid],c[valid]\n        # Suppress duplicate native positions on either side, highest score first.\n        sp,sq,ids=set(),set(),[]\n        for i in np.argsort(-c,kind=\'stable\'):\n            kp=tuple(np.floor(p[i]+.5).astype(int));kq=tuple(np.floor(q[i]+.5).astype(int))\n            if kp in sp or kq in sq:continue\n            sp.add(kp);sq.add(kq);ids.append(i)\n        p,q,c=p[ids],q[ids],c[ids]\n        stats=dict(angle_ccw_deg=k*90,matches=len(p),inliers=0,coverage_iss=0.,coverage_ref=0.,status=\'no_consensus\')\n        if len(p)>=MIN_INLIERS:\n            try:H,m=cv2.findHomography(p,q,cv2.RANSAC,threshold,maxIters=10000,confidence=.999)\n            except cv2.error:H,m=None,None\n            if m is not None and safe_homography(H,ss):\n                good=m.ravel().astype(bool)\n                n=int(good.sum())\n                hs,hr=hull(p[good],ss),hull(q[good],rs)\n                stats.update(inliers=n,coverage_iss=hs,coverage_ref=hr)\n                if n>=MIN_INLIERS and min(hs,hr)>=MIN_HULL:\n                    # Confirm the non-robust fit subsequently used by export is safe too.\n                    from .core import fit_xy\n                    try:\n                        final,_=fit_xy(p[good],q[good],\'homography\',robust=False)\n                    except (ValueError,cv2.error):\n                        final=None\n                    if safe_homography(final,ss):\n                        stats[\'status\']=\'candidate\'\n                        score=(n,min(hs,hr),len(p))\n                        if best is None or score>best[0]:best=(score,p,q,c,good,k)\n        trials.append(stats)\n        progress(\'LightGlue %3d deg: %d matches | %d inliers | cobertura ISS %.2f%% | ref %.2f%% | %s\'%(\n            k*90,stats[\'matches\'],stats[\'inliers\'],100*stats[\'coverage_iss\'],100*stats[\'coverage_ref\'],stats[\'status\']))\n    if best is None:\n        raise ValueError(\'LightGlue: ninguna orientacion supera los minimos exploratorios de inliers y cobertura; no se exporta una solucion.\')\n    _,p,q,c,good,k=best\n    return p,q,c,good,dict(method=METHOD,device=backend.device,max_keypoints=MAX_KEYPOINTS,\n        threshold_native_reference_px=float(threshold),min_inliers=MIN_INLIERS,min_hull_fraction=MIN_HULL,\n        selected_angle_ccw_deg=k*90,trials=trials,control_matches=len(cp),control_median_work_px=control_median,source_work_shape=list(a.shape),reference_work_shape=list(b.shape),\n        source_valid_fraction=float(source_mask.mean()),reference_valid_fraction=float(reference_mask.mean()),\n        preprocessing=\'JPEG grayscale no EXIF rotation; area resize; p1-p99.5; normalized reference gamma .55; native masks\',\n        limitations=\'Full-frame four rotations only; inliers are fit candidates, not independent checks; no crop/scale search.\')\n\n\ndef automatic_points(src,ref,model,limit,device,threshold,progress):\n    if model!=\'homography\':raise ValueError(\'INT002 LightGlue requiere --model homography.\')\n    if getattr(src,\'preprocessing\',{}).get(\'method\',\'none\')!=\'none\':raise ValueError(\'INT002 LightGlue requiere --denoise none.\')\n    if limit<128 or not np.isfinite(threshold) or threshold<=0:raise ValueError(\'Limite o umbral RANSAC invalido.\')\n    if ref.crs is None or not ref.crs.is_projected:raise ValueError(\'INT002 requiere referencia en CRS proyectado.\')\n    if getattr(ref,\'reference_zero_is_nodata\',False):raise ValueError(\'INT002 requiere conservar los ceros validos de OSM.\')\n    a=photo_preview(src,limit);b=reference_preview(ref,limit)\n    backend=Backend(device)\n    p,q,c,good,report=search(a,b,src.mask,ref.mask,threshold,backend,progress)\n    ll=ref.pixel_to_ll(q)\n    if not np.isfinite(ll).all():raise ValueError(\'Coordenadas geograficas no finitas.\')\n    from .core import Point,fit_points\n    pts=[Point(float(x),float(y),float(lon),float(lat),bool(g),\'fit\',METHOD,float(s)) for (x,y),(lon,lat),s,g in zip(p,ll,c,good)]\n    final=fit_points(pts,ref,\'homography\')\n    if not safe_homography(final,src.mask.shape):raise ValueError(\'Homografia final singular en el dominio de la fotografia.\')\n    src.lightglue_report=report\n    progress(\'LightGlue: seleccion %d deg, %d GCP fit activos; sin checks independientes.\'%(report[\'selected_angle_ccw_deg\'],good.sum()))\n    return pts\n'


if __name__=='__main__':main()
