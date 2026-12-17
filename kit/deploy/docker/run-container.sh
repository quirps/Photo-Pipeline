#!/usr/bin/env bash
# Run the staging service container locally or on a GPU VM.
# Usage: kit/deploy/docker/run-container.sh [--gpu] [--tag NAME] [--data DIR]
#        [--port 8789] [--token SECRET] [--name photo-pipeline-stage]
set -euo pipefail

GPU=0
TAG="photo-pipeline-stage:cpu"
DATA_DIR=""
PORT=8789
TOKEN="${STAGE_TOKEN:-}"
NAME="photo-pipeline-stage"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --gpu) GPU=1; TAG="photo-pipeline-stage:gpu"; shift ;;
    --tag) TAG="${2:-}"; shift 2 ;;
    --data) DATA_DIR="${2:-}"; shift 2 ;;
    --port) PORT="${2:-}"; shift 2 ;;
    --token) TOKEN="${2:-}"; shift 2 ;;
    --name) NAME="${2:-}"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if [[ -z "$DATA_DIR" ]]; then DATA_DIR="$PWD/.ai/docker-data"; fi
mkdir -p "$DATA_DIR"

ARGS=(--rm -d --name "$NAME" -p "${PORT}:8789" -v "$DATA_DIR:/data"
      -e "PORT=8789" -e "STAGE_TOKEN=${TOKEN}" -e "PIPELINE_STAGE_AI=0")
if [[ "$GPU" == "1" ]]; then
  ARGS+=(--gpus all -e "PIPELINE_REMBG_THREADS=${PIPELINE_REMBG_THREADS:-4}")
fi
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run "${ARGS[@]}" "$TAG"
echo "[run] name=$NAME port=$PORT data=$DATA_DIR tag=$TAG gpu=$GPU"
for i in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    echo "[run] healthy http://127.0.0.1:${PORT}/health"
    exit 0
  fi
  sleep 2
done
echo "[run] not healthy after 60s; recent logs:" >&2
docker logs --tail 30 "$NAME" >&2 || true
exit 1
