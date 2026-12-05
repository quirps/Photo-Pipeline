#!/usr/bin/env bash
# Start the batch background remover on Linux or macOS.
#
#   bash bgremover/run.sh              # http://127.0.0.1:8790
#   HOST=0.0.0.0 PORT=9000 bash bgremover/run.sh
#   bash bgremover/run.sh --no-rembg   # skip the neural mask, use GrabCut
#
# The first run creates .venv-linux and installs the dependencies. rembg pulls
# onnxruntime and downloads U2Net (about 176 MB) on the first image, so the
# very first item is slow. uv is used when it is installed, which avoids the
# missing-ensurepip problem on minimal Ubuntu images.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(dirname "$here")"
venv="${BGREMOVER_VENV:-$repo/.venv-linux}"
python_bin="${PYTHON:-python3}"
host="${HOST:-127.0.0.1}"
port="${PORT:-8790}"

skip_rembg=0
install_only=0
args=()
for arg in "$@"; do
  case "$arg" in
    --no-rembg) skip_rembg=1 ;;
    --install-only) install_only=1 ;;
    *) args+=("$arg") ;;
  esac
done

if [ ! -x "$venv/bin/python" ]; then
  echo "[run] creating venv at $venv"
  if command -v uv >/dev/null 2>&1; then
    uv venv "$venv" --python "$python_bin"
  else
    if ! "$python_bin" -m venv "$venv"; then
      echo "[run] could not create a venv; install python3-venv or uv"
      exit 1
    fi
  fi
fi

if command -v uv >/dev/null 2>&1; then
  echo "[run] installing base requirements with uv"
  uv pip install --quiet --python "$venv/bin/python" -r "$here/requirements.txt"
else
  echo "[run] installing base requirements"
  "$venv/bin/python" -m pip install --quiet --upgrade pip
  "$venv/bin/python" -m pip install --quiet -r "$here/requirements.txt"
fi

if [ "$skip_rembg" -eq 0 ]; then
  echo "[run] installing rembg (large; the first image downloads U2Net)"
  if command -v uv >/dev/null 2>&1; then
    uv pip install --quiet --python "$venv/bin/python" -r "$here/requirements-rembg.txt" || \
      echo "[run] rembg install failed; continuing with the GrabCut fallback"
  else
    "$venv/bin/python" -m pip install --quiet -r "$here/requirements-rembg.txt" || \
      echo "[run] rembg install failed; continuing with the GrabCut fallback"
  fi
fi

if [ "$install_only" -eq 1 ]; then
  echo "[run] installed. Start with: bash $here/run.sh"
  exit 0
fi

cd "$repo"
echo "[run] http://$host:$port/"
exec "$venv/bin/python" -m bgremover serve --host "$host" --port "$port" "${args[@]}"
