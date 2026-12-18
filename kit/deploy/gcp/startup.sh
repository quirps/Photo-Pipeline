#!/usr/bin/env bash
# GCE startup script for photo-pipeline L4 staging instance.
# Installs Docker + NVIDIA container toolkit + Tailscale, builds the GPU image
# with the baked BiRefNet model, joins the tailnet (hostname photo-pipeline-l4),
# and starts the stage service on :8789 (reachable over Tailscale; GCP firewall
# has no public 8789 ingress, only SSH).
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
TS_AUTHKEY="$(curl -fsS -H 'Metadata-Flavor: Google' \
  http://metadata.google.internal/computeMetadata/v1/instance/attributes/tailscale-auth-key 2>/dev/null || true)"
TAILSCALE_HOSTNAME="${TAILSCALE_HOSTNAME:-photo-pipeline-l4}"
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

# Tailscale: the phone/work batch flow reaches the stage service over the
# tailnet (same convention as the home PC at 100.67.69.72:8789).
if ! command -v tailscale >/dev/null 2>&1; then
  curl -fsSL https://tailscale.com/install.sh | sh
fi
systemctl enable --now tailscaled
if [ -n "$TS_AUTHKEY" ]; then
  tailscale up --hostname="$TAILSCALE_HOSTNAME" --accept-dns=false --authkey="$TS_AUTHKEY" --timeout=60s || true
else
  # Persisted node state reconnects on reboot; on first boot without a key this
  # times out instead of blocking startup (run `tailscale up` interactively).
  tailscale up --hostname="$TAILSCALE_HOSTNAME" --accept-dns=false --timeout=30s || true
fi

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

# Wait for the NVIDIA driver to finish initialising, then (re)configure Docker
# with the NVIDIA runtime + a CDI spec before starting the container. Starting
# the container before the driver/CDI is ready hands it no usable CUDA device
# and onnxruntime silently falls back to CPU.
for i in $(seq 1 60); do
  if nvidia-smi -L >/dev/null 2>&1; then break; fi
  sleep 2
done
nvidia-ctk runtime configure --runtime=docker || true
nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml >/dev/null 2>&1 || true
systemctl restart docker || true

start_stage_container() {
  docker rm -f photo-pipeline-stage >/dev/null 2>&1 || true
  docker run -d --restart unless-stopped --name photo-pipeline-stage \
    --gpus all \
    -p 8789:8789 \
    -v "$DATA_DIR:/data" \
    -e PORT=8789 \
    -e "STAGE_TOKEN=${TOKEN}" \
    -e PIPELINE_STAGE_AI=0 \
    -e PIPELINE_REMBG_THREADS="${PIPELINE_REMBG_THREADS:-4}" \
    "$IMAGE"
}

gpu_visible() {
  docker exec photo-pipeline-stage nvidia-smi -L >/dev/null 2>&1
}

start_stage_container
GPU_OK=0
for i in $(seq 1 15); do
  if gpu_visible; then GPU_OK=1; break; fi
  sleep 2
done
if [ "$GPU_OK" != "1" ]; then
  echo "[startup] CUDA not visible in container; refreshing CDI + recreating container"
  nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml >/dev/null 2>&1 || true
  systemctl restart docker || true
  sleep 5
  start_stage_container
  for i in $(seq 1 15); do
    if gpu_visible; then GPU_OK=1; break; fi
    sleep 2
  done
fi
if [ "$GPU_OK" = "1" ]; then
  echo "[startup] CUDA visible in container"
else
  echo "[startup] WARNING: CUDA still not visible; staging will fall back to CPU"
fi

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
