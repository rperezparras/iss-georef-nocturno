#!/usr/bin/env python3
"""CONS003: reconstruccion del entorno CLI de ISS GeoRef v0.1.0.

Python 3.12, Linux x86_64, GPU NVIDIA compatible con PyTorch CUDA 12.8.
Requiere respaldo autorizado del motor y dos pesos preentrenados verificados.
No genera referencias geograficas ni copia credenciales. No modifica run.sh.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
WEIGHTS = {
    'superpoint_v1.pth': '52b6708629640ca883673b5d5c097c4ddad37d8048b33f09c8ca0d69db12c40e',
    'superpoint_lightglue_v0-1_arxiv.pth': '6ff7040d0a497fc6639337946d7538dae07428c18f77a067a0b5a960e7cc551a',
}
TREES = ('iss-georef-main', 'iss-georef-desarrollo')
SCIENTIFIC = ('opencv-python-headless', 'rasterio', 'pyproj', 'scipy',
              'scikit-image', 'requests', 'threadpoolctl', 'skyfield', 'sgp4',
              'earthengine-api', 'pyogrio', 'geopandas', 'shapely', 'osmnx',
              'photutils', 'astropy', 'kornia')
EXCLUDED = {'iss-georef', 'lightglue', 'pip', 'setuptools'}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verify(path, expected):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), f'Falta archivo regular: {path}')
    require(digest(path) == expected, f'SHA256 no coincide: {path}')


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def run(*args, **kwargs):
    return subprocess.run([str(x) for x in args], check=True, **kwargs)


def git(path, *args):
    return run('git', '-C', path, *args, capture_output=True, text=True).stdout.strip()


def regular_dir(path, create=False):
    require(not path.is_symlink(), f'No se permite enlace de directorio: {path}')
    if create:
        path.mkdir(parents=True, exist_ok=True)
    require(path.is_dir(), f'Falta directorio: {path}')
    require(path.resolve() == path, f'Directorio externo o con enlaces: {path}')


def verify_tree(base, manifest):
    for name, h in manifest.items():
        path = base / name
        require(path.resolve().is_relative_to(base.resolve()), f'Ruta externa: {path}')
        verify(path, h)


def restore_motor(programs, backup, manifest):
    sidecar = backup.with_name(backup.name + '.sha256')
    line = sidecar.read_text(encoding='utf-8').strip().split(maxsplit=1)
    require(len(line) == 2 and re.fullmatch(r'[0-9a-f]{64}', line[0]) and
            line[1].lstrip('*') == backup.name, f'SHA256 lateral invalido: {sidecar}')
    verify(backup, line[0])
    print('Respaldo SHA256: correcto', flush=True)
    existing = [((programs / n).exists() or (programs / n).is_symlink()) for n in TREES]
    require(all(existing) or not any(existing), 'Restauracion parcial existente: no se sobrescribe.')
    if not any(existing):
        with tempfile.TemporaryDirectory(dir=programs, prefix='.restaurar_') as tmp:
            stage = Path(tmp)
            with tarfile.open(backup, 'r:gz') as archive:
                names = list(manifest) + ['iss-georef-desarrollo/INT002_manifest.json']
                members = [archive.getmember(n) for n in names]
                require(all(m.isfile() for m in members), 'Entrada no regular en el respaldo.')
                archive.extractall(stage, members=members, filter='data')
            verify_tree(stage, manifest)
            for name in TREES:
                (stage / name).rename(programs / name)
    for name in TREES:
        regular_dir(programs / name)
    verify_tree(programs, manifest)
    print('Motor: todos los SHA256 coinciden.', flush=True)


def verify_lightglue(lg, revision):
    regular_dir(lg)
    require(git(lg, 'rev-parse', '--show-toplevel') == str(lg), 'Repositorio LightGlue no independiente.')
    require(git(lg, 'rev-parse', 'HEAD') == revision, 'Commit de LightGlue incorrecto.')
    require(not git(lg, 'status', '--porcelain'), 'LightGlue tiene modificaciones locales.')
    print('LightGlue:', revision, flush=True)


def check_weights(folder):
    regular_dir(folder)
    for name, h in WEIGHTS.items():
        verify(folder / name, h)
        print(h, name, flush=True)


def verify_and_copy_weights(source, dest):
    check_weights(source)
    regular_dir(dest, create=True)
    for name, h in WEIGHTS.items():
        target = dest / name
        if not target.exists() and not target.is_symlink():
            with tempfile.NamedTemporaryFile(dir=dest, prefix='.peso_', delete=False) as f:
                tmp = Path(f.name)
            try:
                shutil.copyfile(source / name, tmp)
                verify(tmp, h)
                tmp.rename(target)
            finally:
                tmp.unlink(missing_ok=True)
        verify(target, h)


def constraints_text(inventory):
    return ''.join(f'{name}=={ver}\n' for name, ver in sorted(inventory['dependencies'].items())
                   if name.lower() not in EXCLUDED)


def runtime_check(python, dev, lg, cache, inventory):
    env = os.environ.copy()
    env.update(PYTHONPATH=str(dev), PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1', TORCH_HOME=str(cache))
    env.pop('PYTHONHOME', None)
    run(python, '-c', '''
import importlib.metadata as md
import json
from pathlib import Path
import re
import sys
import cv2
import numpy as np
import rasterio
import pyogrio
import skyfield
import ee
import torch
import torchvision
import iss_georef
import lightglue
from iss_georef.core import Raster, Point, fit_points, export
from iss_georef.lightglue_runtime import Backend

def need(ok, message):
    if not ok:
        raise RuntimeError(message)

root = Path(sys.argv[1])
inv = json.loads((root / 'reproducibilidad/entorno.json').read_text())
need(Path(sys.prefix).resolve() == (root / '.venv').resolve(), 'Entorno Python incorrecto')
need(Path(iss_georef.__file__).resolve().parent.parent == root / 'programas/iss-georef-desarrollo', 'Motor externo')
need(Path(lightglue.__file__).resolve().parent.parent == root / 'programas/LightGlue', 'LightGlue externo')
need(iss_georef.__version__ == inv['iss_georef_version'], 'Version motor incorrecta')
need(torch.__version__ == inv['torch'], 'Version PyTorch incorrecta')
need(torch.version.cuda == inv['cuda_build'] and torch.cuda.is_available(), 'CUDA no disponible o incompatible')
need(Path(torch.hub.get_dir()).resolve() == root / '.local/torch/hub', 'Cache Torch externa')
need('OSM' in pyogrio.list_drivers(), 'Pyogrio sin controlador OSM')
normalize = lambda s: re.sub(r'[-_.]+', '-', s).lower()
versions = {normalize(d.metadata['Name']): d.version for d in md.distributions() if d.metadata['Name']}
for name, ver in inv['dependencies'].items():
    key = normalize(name)
    if key in versions and key not in ('pip', 'setuptools', 'iss-georef', 'lightglue'):
        need(versions[key] == ver, f'Version distinta: {name} {versions[key]} != {ver}')
for name in sys.argv[2:]:
    need(normalize(name) in versions, f'Falta dependencia: {name}')
print('Python:', sys.version.split()[0])
print('PyTorch:', torch.__version__, '| Torchvision:', torchvision.__version__)
print('CUDA:', torch.version.cuda, '| GPU:', torch.cuda.get_device_name(0))
print('Motor:', iss_georef.__version__, '| Rasterio:', rasterio.__version__, '| OpenCV:', cv2.__version__)
print('pip:', versions.get('pip'), '| setuptools:', versions.get('setuptools'))
a = torch.ones((256, 256), device='cuda')
need(torch.all(a @ a == 256).item(), 'Fallo calculo matricial CUDA')
image = np.zeros((512, 512), dtype=np.float32)
rng = np.random.default_rng(42)
for i in range(300):
    x, y = rng.integers(10, 502, size=2)
    cv2.circle(image, (int(x), int(y)), 3, 1.0, -1)
backend = Backend('cuda')
f = backend.extract(image)
p, q, _ = backend.match(f, f)
need(len(p) >= 20, 'Control positivo insuficiente')
error = float(np.median(np.linalg.norm(p-q, axis=1)))
need(np.isfinite(error) and error < 1, 'Error de autocorrespondencia')
print(f'SUPERPOINT + LIGHTGLUE: {len(p)} correspondencias, mediana {error:.6f} px')
''', ROOT, *SCIENTIFIC, env=env)
    pip = subprocess.run([str(python), '-m', 'pip', 'check'], env=env, text=True, capture_output=True)
    output = (pip.stdout + pip.stderr).strip()
    print(output, flush=True)
    allowed = {'lightglue 0.0 requires matplotlib, which is not installed.',
               'lightglue 0.0 requires opencv-python, which is not installed.'}
    if pip.returncode:
        require(pip.returncode == 1 and bool(output) and set(output.splitlines()) <= allowed,
                'Incompatibilidades de dependencias no previstas.')
        print('Solo advertencias de metadatos conocidas de LightGlue (modo CLI headless).', flush=True)
    run('bash', ROOT / 'run.sh', '--help', env=env, cwd=ROOT, stdout=subprocess.DEVNULL)
    print('CLI del coordinador: correcto.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backup', type=Path, help='tar.gz autorizado del motor; debe tener .sha256 al lado')
    parser.add_argument('--pesos', type=Path, help='directorio con los dos .pth exactos, p. ej. ~/.cache/torch/hub/checkpoints')
    parser.add_argument('--check', action='store_true', help='solo verifica una instalacion existente; no instala ni descarga')
    args = parser.parse_args()
    if not args.check and (args.backup is None or args.pesos is None):
        parser.error('La instalacion necesita --backup y --pesos. Para verificar: --check.')
    require(sys.version_info[:2] == (3, 12), 'Se requiere Python 3.12 para este perfil.')
    require(platform.system() == 'Linux' and platform.machine() == 'x86_64', 'Perfil probado: Linux x86_64.')
    require(ROOT != Path.home().resolve() and ROOT.is_dir(), 'Raiz inesperada.')
    for tool in ('git', 'ogr2ogr', 'curl', 'bash'):
        require(shutil.which(tool), f'Falta herramienta del sistema: {tool}')
    require((ROOT / '.git').exists(), 'Ejecutar en un clon del repositorio ISS GeoRef.')
    repro = ROOT / 'reproducibilidad'
    inventory = load_json(repro / 'entorno.json')
    manifest = load_json(repro / 'dependencia_iss_georef_sha256.json')
    require(inventory['version'] == 'v0.1.0', 'Inventario no compatible con este instalador.')
    verify_tree(ROOT, load_json(repro / 'codigo_sha256.json'))
    programs, data, local, venv = [ROOT / n for n in ('programas', 'datos', '.local', '.venv')]
    # Reject the operational clone BEFORE making any changes.
    for path in (programs, data, local, venv):
        require(not path.is_symlink(), f'Ruta enlazada: {path}. Usar un clon aislado.')
        if path.exists():
            regular_dir(path)
    dev = programs / TREES[1]
    lg = programs / 'LightGlue'
    python = venv / 'bin/python'
    cache = local / 'torch'
    checkpoints = cache / 'hub/checkpoints'
    for path in (dev, programs / TREES[0], lg, cache, cache / 'hub', checkpoints):
        require(not path.is_symlink(), f'Ruta enlazada: {path}')
    if not args.check:
        backup, source = args.backup.expanduser().absolute(), args.pesos.expanduser().resolve()
        require(backup.is_file(), f'Falta respaldo: {backup}')
        check_weights(source)
        require(shutil.disk_usage(ROOT).free >= 25 * 1024**3, 'Se requieren al menos 25 GiB libres (margen de instalacion).')
        for path in (programs, data, local):
            regular_dir(path, create=True)
        restore_motor(programs, backup, manifest)
        if not venv.exists():
            run(sys.executable, '-m', 'venv', venv)
        require(python.is_file() and (venv / 'pyvenv.cfg').is_file(), 'Entorno virtual local incompleto.')
        link = dev / '.venv'
        if not link.exists() and not link.is_symlink():
            link.symlink_to('../../.venv', target_is_directory=True)
        require(link.is_symlink() and link.resolve() == venv.resolve(), 'Enlace de entorno incorrecto.')
        constraints = local / 'constraints-fenix.txt'
        require(not constraints.is_symlink(), 'Restricciones enlazadas; no se modifican.')
        content = constraints_text(inventory)
        if constraints.exists():
            require(constraints.read_text() == content, 'Restricciones existentes distintas; no se sobrescriben.')
        else:
            constraints.write_text(content, encoding='utf-8')
        pip_env = os.environ.copy()
        pip_env.pop('PYTHONPATH', None)
        pip_env.pop('PYTHONHOME', None)
        pip_env.update(PYTHONNOUSERSITE='1', PIP_REQUIRE_VIRTUALENV='1')
        run(python, '-m', 'pip', 'install', '--index-url', 'https://download.pytorch.org/whl/cu128',
            '--extra-index-url', 'https://pypi.org/simple', '--constraint', constraints,
            'torch==' + inventory['torch'], 'torchvision==' + inventory['dependencies']['torchvision'], env=pip_env)
        run(python, '-m', 'pip', 'install', '--constraint', constraints, *SCIENTIFIC, env=pip_env)
        if not lg.exists():
            run('git', 'clone', 'https://github.com/cvg/LightGlue.git', lg)
            run('git', '-C', lg, 'checkout', '--detach', inventory['lightglue_commit'])
        verify_lightglue(lg, inventory['lightglue_commit'])
        run(python, '-m', 'pip', 'install', '--no-deps', '-e', lg, env=pip_env)
        verify_and_copy_weights(source, checkpoints)
    for path in (programs, data, local, venv, dev, programs / TREES[0], cache, cache / 'hub', checkpoints):
        regular_dir(path)
    require((dev / '.venv').is_symlink() and (dev / '.venv').resolve() == venv.resolve(), 'Enlace al entorno independiente incorrecto.')
    verify_tree(programs, manifest)
    verify_lightglue(lg, inventory['lightglue_commit'])
    check_weights(checkpoints)
    run('ogr2ogr', '--version')
    runtime_check(python, dev, lg, cache, inventory)
    print('\nCONS003: COMPROBACIONES DE INSTALACION SUPERADAS', flush=True)
    print('Para ejecutar use TORCH_HOME="$PWD/.local/torch" bash run.sh ...', flush=True)
    print('La validacion geografica y la regresion con datos reales son pruebas separadas.', flush=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print('ERROR:', exc, file=sys.stderr)
        sys.exit(1)
