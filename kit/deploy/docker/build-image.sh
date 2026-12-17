#!/usr/bin/env bash
# Build the staging service image on Linux/WSL from this repo.
# Usage: kit/deploy/docker/build-image.sh [--gpu] [--tag NAME]
# Env:
#   MODEL_FILE  path to birefnet-general-lite.onnx
#               (default: ~/.rembg/models/birefnet-general-lite/birefnet-general-lite.onnx,
#                then /mnt/c/Users/Joe/.rembg/models/birefnet-general-lite/birefnet-general-lite.onnx)
set -euo pipefail

GPU=0
TAG=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --gpu) GPU=1; shift ;;
    --tag) TAG="${2:-}"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
if [[ -z "$TAG" ]]; then
  if [[ "$GPU" == "1" ]]; then TAG="photo-pipeline-stage:gpu"; else TAG="photo-pipeline-stage:cpu"; fi
fi

MODEL_FILE="${MODEL_FILE:-}"
if [[ -z "$MODEL_FILE" ]]; then
  for cand in \
    "$HOME/.rembg/models/birefnet-general-lite/birefnet-general-lite.onnx" \
    "/mnt/c/Users/Joe/.rembg/models/birefnet-general-lite/birefnet-general-lite.onnx" \
    "$ROOT/.rembg/models/birefnet-general-lite/birefnet-general-lite.onnx"; do
    if [[ -f "$cand" ]]; then MODEL_FILE="$cand"; break; fi
  done
fi
if [[ -z "$MODEL_FILE" || ! -f "$MODEL_FILE" ]]; then
  echo "birefnet-general-lite.onnx not found; set MODEL_FILE=/path/to/model.onnx" >&2
  exit 1
fi

CTX="$(mktemp -d "${TMPDIR:-/tmp}/pp-docker-XXXXXX")"
cleanup() { rm -rf "$CTX"; }
trap cleanup EXIT

mkdir -p "$CTX/kit" "$CTX/deploy" "$CTX/models/models/birefnet-general-lite"
cp -a "$ROOT/kit/server" "$CTX/kit/server"
cp -a "$ROOT/kit/tools" "$CTX/kit/tools"
# Drop local traces/caches from the build context.
find "$CTX/kit" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$CTX/kit" -type f \( -name '*.trace.jsonl' -o -name '*.log' \) -delete 2>/dev/null || true
cp -a "$ROOT/kit/deploy/docker/." "$CTX/deploy/"
cp "$MODEL_FILE" "$CTX/models/models/birefnet-general-lite/birefnet-general-lite.onnx"

DOCKERFILE="$CTX/deploy/Dockerfile"
if [[ "$GPU" == "1" ]]; then
  DOCKERFILE="$CTX/deploy/Dockerfile.gpu"
fi

echo "[build] tag=$TAG dockerfile=$(basename "$DOCKERFILE") model_mb=$(( $(stat -c%s "$MODEL_FILE") / 1048576 ))"
docker build --pull -f "$DOCKERFILE" -t "$TAG" "$CTX"
echo "[build] done tag=$TAG image=$(docker image inspect --format '{{.Id}}' "$TAG" | cut -c1-19)"
