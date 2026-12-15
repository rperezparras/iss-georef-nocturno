#!/usr/bin/env python3
"""Prepare the frozen repository against an existing, working INT007.3b project.
Does not install packages, change the working code, or connect to a remote.
"""
import argparse
import hashlib
import importlib.metadata as md
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verify(path, expected):
    if not path.is_file() or digest(path) != expected:
        raise ValueError(f'Falta o difiere: {path}. No se cambia ni se sobrescribe el codigo.')


def run(*args, **kw):
    return subprocess.run(list(map(str, args)), check=True, **kw)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def save_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')


def git_value(path, *args):
    p = subprocess.run(['git', '-C', str(path), *args], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None


def link_check(name, target):
    p = ROOT/name
    if p.is_symlink():
        if p.resolve() != target.resolve():
            raise ValueError(f'Enlace {p} apunta a otro proyecto.')
    elif p.exists():
        raise ValueError(f'Ya existe {p}; no se sustituye.')
    else:
        p.symlink_to(target, target_is_directory=True)


def backup_source(project, original, dev):
    parent = project/'archivo/versiones'; parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    path = parent/f'ISS_GeoRef_dependencias_locales_v0.1.0_{stamp}.tar.gz'
    with tarfile.open(path, 'x:gz') as archive:
        for tree in (original, dev):
            files = sorted((tree/'iss_georef').rglob('*.py')) + [tree/'pyproject.toml']
            if (tree/'INT002_manifest.json').is_file():
                files += [tree/'INT002_manifest.json']
            for f in files:
                if f.is_symlink() or not f.is_file() or not f.resolve().is_relative_to(tree):
                    raise ValueError(f'Archivo de dependencia no regular: {f}')
                archive.add(f, arcname=f'{tree.name}/{f.relative_to(tree)}', recursive=False)
    path.with_name(path.name+'.sha256').write_text(f'{digest(path)}  {path.name}\n')
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--proyecto', type=Path, default=Path.home()/'ISS_GeoRef_Proyecto')
    p.add_argument('--sin-commit', action='store_true', help='Prepare and stage, but do not commit.')
    a = p.parse_args(); project = a.proyecto.expanduser().resolve(strict=True)
    if ROOT == project or ROOT.is_relative_to(project):
        raise ValueError('Utiliza un repositorio independiente, fuera del proyecto operativo.')
    if not shutil.which('git'):
        raise RuntimeError('Git no esta disponible.')
    if (ROOT/'.git').exists():
        raise RuntimeError('Este repositorio ya tiene Git; no se reinicializa. Consulta README.md.')
    for d in ('scripts','datos','programas'):
        if not (project/d).is_dir(): raise FileNotFoundError(project/d)
    expected = read_json(ROOT/'reproducibilidad/codigo_sha256.json')
    for name, h in expected.items():
        verify(ROOT/name, h)
        current = project/name
        # The integration patch is preserved as an installation tool; only its
        # applied manifest is essential at runtime. It may have been stored elsewhere.
        if Path(name).name == 'integrar_lightglue_iss_georef.py' and not current.exists():
            continue
        verify(current, h)
    print('CODIGO ACTIVO: hashes coinciden con la version conservada.', flush=True)
    original = (project/'programas/iss-georef-main').resolve(strict=True)
    dev = (project/'programas/iss-georef-desarrollo').resolve(strict=True)
    if original == dev or dev.name != 'iss-georef-desarrollo':
        raise ValueError('Copia INT002 no independiente o nombre inesperado.')
    manifest = read_json(dev/'INT002_manifest.json')
    if manifest.get('development_version') != '0.85.22+lightglue.int002':
        raise ValueError('Version INT002 inesperada.')
    for name,h in manifest['base_sha256'].items(): verify(original/name,h)
    for name,h in manifest['patched_sha256'].items(): verify(dev/name,h)
    if (dev/'.venv/bin/python').resolve() != Path(sys.executable).resolve():
        raise ValueError('Ejecuta este script con el Python del entorno existente INT002.')
    # Check before creating links, local backup or Git.
    for name in ('programas','datos'):
        q = ROOT/name
        if (q.exists() or q.is_symlink()) and (not q.is_symlink() or q.resolve() != (project/name).resolve()):
            raise ValueError(f'Ruta local incompatible: {q}')
    runtime_files = {f'{tree.name}/{f.relative_to(tree)}':digest(f)
                     for tree in (original,dev)
                     for f in sorted((tree/'iss_georef').rglob('*.py'))+[tree/'pyproject.toml']}
    lg = project/'programas/LightGlue'
    lg_top = git_value(lg,'rev-parse','--show-toplevel') if lg.is_dir() else None
    lg_commit = git_value(lg,'rev-parse','HEAD') if lg_top and Path(lg_top).resolve()==lg.resolve() else None
    lg_dirty = git_value(lg,'status','--porcelain') if lg_commit else None
    deps = sorted({(d.metadata['Name'],d.version) for d in md.distributions() if d.metadata['Name']},key=lambda r:r[0].lower())
    import torch
    import lightglue
    cuda = bool(torch.cuda.is_available())
    if not cuda: raise RuntimeError('CUDA no disponible en el entorno actual; no se congela como entorno validado.')
    ogr = shutil.which('ogr2ogr')
    if not ogr: raise RuntimeError('Falta ogr2ogr, requerido por el proveedor PBF.')
    ogr_version = run(ogr,'--version',capture_output=True,text=True).stdout.strip()
    runtime = {'version':'v0.1.0','python':platform.python_version(),'platform':platform.platform(),
               'torch':str(torch.__version__),'cuda_build':torch.version.cuda,'cuda_available':cuda,
               'gpu':torch.cuda.get_device_name(0),'ogr2ogr':ogr_version,
               'lightglue_commit':lg_commit,'lightglue_worktree_clean':None if lg_dirty is None else not bool(lg_dirty),
               'dependencies':dict(deps),'iss_georef_version':manifest['development_version'],
               'note':'Version inventory, not a portable lockfile. No credentials, editable-install URLs or local paths.'}
    save_json(ROOT/'reproducibilidad/entorno.json',runtime)
    save_json(ROOT/'reproducibilidad/dependencia_iss_georef_sha256.json',runtime_files)
    link_check('programas',project/'programas'); link_check('datos',project/'datos')
    archive = backup_source(project,original,dev)
    print('RESPALDO PRIVADO LOCAL:',archive,flush=True)
    if lg_commit is None or lg_dirty:
        print('AVISO: no se pudo fijar un commit limpio de LightGlue. Revisar entorno.json.',flush=True)
    # Parse all the bundled code without creating bytecode files.
    for path in sorted((ROOT/'scripts').glob('*.py')) + sorted((ROOT/'herramientas').glob('*.py')):
        compile(path.read_text(encoding='utf-8'),str(path),'exec')
    run('git','init','-b','main',cwd=ROOT)
    run('git','add','--','.gitignore','README.md','CHANGELOG.md','run.sh','preparar_local.py','docs','scripts','herramientas','reproducibilidad',cwd=ROOT)
    tracked=git_value(ROOT,'ls-files').splitlines()
    if any(n.split('/')[0] in ('programas','datos','.local') for n in tracked):
        raise RuntimeError('Datos locales staged: no continuar.')
    if not a.sin_commit:
        if git_value(ROOT,'var','GIT_AUTHOR_IDENT') and git_value(ROOT,'var','GIT_COMMITTER_IDENT'):
            run('git','commit','-m','Freeze INT007.3b as v0.1.0',cwd=ROOT)
            run('git','tag','-a','v0.1.0','-m','Initial frozen research prototype',cwd=ROOT)
        else:
            print('Git preparado; falta configurar identidad Git para crear el commit.',flush=True)
    run('git','status','--short','--branch',cwd=ROOT)
    if shutil.which('gh'):
        auth=subprocess.run(['gh','auth','status'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
        print('GITHUB CLI:', 'autenticado' if auth else 'sin autenticar')
    else: print('GITHUB CLI: no instalado; se puede usar Git con un remoto privado.')
    print('REPOSITORIO LOCAL:',ROOT)
    print('No se ha publicado nada. Revisa los archivos antes de conectar un remoto.')


if __name__ == '__main__':
    main()
