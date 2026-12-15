#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
DEV="$ROOT/programas/iss-georef-desarrollo"
PY="$DEV/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
    echo "Falta el entorno INT002. Consulta README.md y ejecuta preparar_local.py." >&2
    exit 1
fi
if [[ $# -eq 0 ]]; then
    echo "Uso: bash run.sh /ruta/foto.JPG [opciones del coordinador]" >&2
    exit 1
fi
if [[ "$1" == --help || "$1" == -h ]]; then
    exec env PYTHONPATH="$DEV" "$PY" "$ROOT/scripts/georreferenciar_iss_v3.py" --help
fi
PHOTO="$(realpath -e -- "$1")"; shift
OUT="$ROOT/datos/localizacion/v0.1.0/$(basename -- "${PHOTO%.*}")/$(date -u +%Y%m%dT%H%M%SZ)"
HAS_OUT=0
for arg in "$@"; do
    case "$arg" in --out|--out=*) HAS_OUT=1;; esac
done
cd "$ROOT"
if [[ "$HAS_OUT" -eq 0 ]]; then
    set -- "$@" --out "$OUT"
fi
exec env PYTHONPATH="$DEV" "$PY" -u "$ROOT/scripts/georreferenciar_iss_v3.py" "$PHOTO" "$@" --root "$ROOT"
