#!/usr/bin/env bash
# Live Linux test: unit suites, then a real HTTP batch against a local server.
# Works in WSL or a plain Ubuntu host. The venv lives outside the repo because
# /mnt/c is slow; override with BGREMOVER_LINUX_VENV.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(dirname "$(dirname "$here")")"
venv="${BGREMOVER_LINUX_VENV:-$HOME/.cache/bgremover-venv}"
py_bin="${PYTHON:-python3}"
port="${PORT:-8799}"

echo "[live] host python: $("$py_bin" --version 2>&1)"

if [ -x "$venv/bin/python" ] && "$venv/bin/python" -c "import cv2, fastapi" >/dev/null 2>&1; then
  echo "[live] reusing venv at $venv"
else
  rm -rf "$venv"
  if command -v uv >/dev/null 2>&1; then
    echo "[live] creating venv with uv at $venv"
    uv venv "$venv" --python "$py_bin"
    echo "[live] installing test dependencies with uv (first run can take a few minutes)"
    uv pip install --quiet --python "$venv/bin/python" -r "$here/../requirements.txt" httpx
  else
    echo "[live] creating venv at $venv"
    if ! "$py_bin" -m venv "$venv"; then
      echo "[live] venv failed; install python3-venv or uv"
      exit 1
    fi
    echo "[live] installing test dependencies (first run can take a few minutes)"
    "$venv/bin/python" -m pip install --quiet --upgrade pip
    "$venv/bin/python" -m pip install --quiet -r "$here/../requirements.txt" httpx
  fi
fi

cd "$repo"

echo "[live] engine tests"
"$venv/bin/python" "$here/test_engine.py"

echo "[live] batch tests"
"$venv/bin/python" "$here/test_batch.py"

echo "[live] api tests"
"$venv/bin/python" "$here/test_api.py"

log="${TMPDIR:-/tmp}/bgremover-live-$port.log"
echo "[live] starting server on 127.0.0.1:$port (log $log)"
"$venv/bin/python" -m bgremover serve --host 127.0.0.1 --port "$port" >"$log" 2>&1 &
pid=$!

cleanup() {
  if kill -0 "$pid" 2>/dev/null; then
    echo "[live] stopping server pid=$pid"
    kill "$pid" 2>/dev/null || true
  fi
  wait "$pid" 2>/dev/null || true
}
trap cleanup EXIT

start=$(date +%s)
if ! "$venv/bin/python" "$here/wait_health.py" "http://127.0.0.1:$port/health" 45; then
  echo "[live] server did not become healthy; last 40 log lines:"
  tail -n 40 "$log" || true
  exit 1
fi
echo "[live] health ok after $(( $(date +%s) - start ))s"

"$venv/bin/python" "$here/live_http.py" --base "http://127.0.0.1:$port"

echo "LIVE_LINUX_OK log=$log"
