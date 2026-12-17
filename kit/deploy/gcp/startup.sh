#!/usr/bin/env bash
# GCE startup script for photo-pipeline L4 staging instance.
# Installs Docker + NVIDIA container toolkit, builds the GPU image with the
# baked BiRefNet model, and starts the stage service bound to localhost:8789.
set -euxo pipefail

LOG=/var/log/pp-stage-startup.log
exec > >(tee -a "$LOG") 2>&1

REPO_URL="${REPO_URL:-https://github.com/quirps/Photo-Pipeline.git}"
REPO_DIR=/opt/photo-pipeline
MODEL_DIR=/opt/photo-pipeline-model
MODEL_FILE="$MODEL_DIR/birefnet-general-lite.onnx"
MODEL_URL="https://github.com/danielgatis/rembg/releases/download/v0.0.0/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx"
DATA_DIR=/opt/pp-data
TOKEN="$(curl -fsS -H 'Metadata-Flavor: Google' \
  http://metadata.google.internal/computeMetadata/v1/instance/attributes/stage-token 2>/dev/null || true)"
IMAGE="photo-pipeline-stage:gpu"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates curl git gnupg docker.io

if ! command -v nvidia-ctk >/dev/null 2>&1; then
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update
  apt-get install -y --no-install-recommends nvidia-container-toolkit
fi
nvidia-ctk runtime configure --runtime=docker || true
systemctl enable docker
systemctl restart docker

mkdir -p "$MODEL_DIR" "$DATA_DIR"
if [ ! -f "$MODEL_FILE" ]; then
  echo "[startup] downloading model"
  curl -fL --retry 5 --retry-delay 5 -o "$MODEL_FILE.tmp" "$MODEL_URL"
  mv "$MODEL_FILE.tmp" "$MODEL_FILE"
fi

if [ ! -d "$REPO_DIR/.git" ]; then
  git clone --depth 1 "$REPO_URL" "$REPO_DIR"
else
  git -C "$REPO_DIR" fetch --depth 1 origin main
  git -C "$REPO_DIR" reset --hard origin/main
fi

cd "$REPO_DIR"
MODEL_FILE="$MODEL_FILE" bash kit/deploy/docker/build-image.sh --gpu --tag "$IMAGE"

docker rm -f photo-pipeline-stage >/dev/null 2>&1 || true
docker run -d --restart unless-stopped --name photo-pipeline-stage \
  --gpus all \
  -p 127.0.0.1:8789:8789 \
  -v "$DATA_DIR:/data" \
  -e PORT=8789 \
  -e "STAGE_TOKEN=${TOKEN}" \
  -e PIPELINE_STAGE_AI=0 \
  -e PIPELINE_REMBG_THREADS="${PIPELINE_REMBG_THREADS:-4}" \
  "$IMAGE"

for i in $(seq 1 60); do
  if curl -fsS --max-time 3 http://127.0.0.1:8789/health >/dev/null 2>&1; then
    echo "[startup] stage service healthy after $((i * 2))s"
    date -u +%Y-%m-%dT%H:%M:%SZ > /opt/pp-ready
    exit 0
  fi
  sleep 2
done
echo "[startup] stage service did not become healthy"
docker logs --tail 60 photo-pipeline-stage || true
exit 1
