#!/usr/bin/env bash
# GCE startup script for photo-pipeline L4 staging instance.
# Boots fast: installs nothing that is already present, skips Tailscale unless
# an auth key is configured, reuses the last GPU image when the repo commit has
# not changed, then starts the stage service on :8789 and verifies that CUDA is
# actually visible inside the container before declaring ready.
set -euo pipefail

LOG=/var/log/pp-stage-startup.log
exec > >(tee -a "$LOG") 2>&1
T0=$(date +%s)
say() { echo "[startup +$(( $(date +%s) - T0 ))s] $*"; }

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
if ! command -v docker >/dev/null 2>&1 || ! command -v git >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1; then
  say "installing base packages"
  apt-get update
  apt-get install -y --no-install-recommends ca-certificates curl git gnupg docker.io
fi

if ! command -v nvidia-smi >/dev/null 2>&1; then
  say "installing NVIDIA driver"
  apt-get update
  apt-get install -y --no-install-recommends nvidia-driver-580-server \
    || apt-get install -y --no-install-recommends nvidia-driver-580 || true
  modprobe nvidia || true
  modprobe nvidia_uvm || true
  udevadm settle || true
fi

if ! command -v nvidia-ctk >/dev/null 2>&1; then
  say "installing nvidia-container-toolkit"
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update
  apt-get install -y --no-install-recommends nvidia-container-toolkit
fi
systemctl enable docker >/dev/null 2>&1 || true
systemctl start docker >/dev/null 2>&1 || true
# The snapshot disk contains the previous stage container; Docker's restart
# policy would bring it up with stale code/token and answer /health before this
# script finishes. Remove it immediately and only start the fresh one below.
docker rm -f photo-pipeline-stage >/dev/null 2>&1 || true
rm -f /opt/pp-ready 2>/dev/null || true

# Tailscale is only used when an auth key is configured; otherwise skip it
# (the old unconditional `tailscale up --timeout=30s` wasted ~30s per boot).
if [ -n "$TS_AUTHKEY" ]; then
  if ! command -v tailscale >/dev/null 2>&1; then
    curl -fsSL https://tailscale.com/install.sh | sh
  fi
  systemctl enable --now tailscaled
  tailscale up --hostname="$TAILSCALE_HOSTNAME" --accept-dns=false --authkey="$TS_AUTHKEY" --timeout=60s || true
fi

mkdir -p "$MODEL_DIR" "$DATA_DIR"
if [ ! -f "$MODEL_FILE" ]; then
  say "downloading model"
  curl -fL --retry 5 --retry-delay 5 -o "$MODEL_FILE.tmp" "$MODEL_URL"
  mv "$MODEL_FILE.tmp" "$MODEL_FILE"
fi

if [ ! -d "$REPO_DIR/.git" ]; then
  git clone --depth 1 "$REPO_URL" "$REPO_DIR"
else
  git -C "$REPO_DIR" fetch --depth 1 origin main
  git -C "$REPO_DIR" reset --hard origin/main
fi
COMMIT="$(git -C "$REPO_DIR" rev-parse HEAD)"
STAMP="$(cat /opt/pp-image-stamp 2>/dev/null || true)"
if ! docker image inspect "$IMAGE" >/dev/null 2>&1 || [ "$STAMP" != "$COMMIT" ]; then
  say "building GPU image for $COMMIT"
  cd "$REPO_DIR"
  MODEL_FILE="$MODEL_FILE" bash kit/deploy/docker/build-image.sh --gpu --tag "$IMAGE"
  echo "$COMMIT" > /opt/pp-image-stamp
else
  say "GPU image up to date ($COMMIT)"
fi

# Wait for the NVIDIA driver, make sure Docker has the NVIDIA runtime + a CDI
# spec, then start the container. The container must be able to see the GPU;
# a container started before the driver/CDI is ready gets no usable CUDA device
# and onnxruntime silently falls back to CPU.
for i in $(seq 1 60); do
  if nvidia-smi -L >/dev/null 2>&1; then break; fi
  sleep 1
done
if ! grep -q '"nvidia"' /etc/docker/daemon.json 2>/dev/null; then
  say "configuring docker nvidia runtime"
  nvidia-ctk runtime configure --runtime=docker || true
  systemctl restart docker || true
fi
if [ ! -s /etc/cdi/nvidia.yaml ] && nvidia-ctk cdi generate --help >/dev/null 2>&1; then
  say "generating NVIDIA CDI spec"
  nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml >/dev/null 2>&1 || true
fi
say "nvidia driver ready: $(nvidia-smi -L 2>/dev/null | head -1)"

NVIDIA_RUNTIME_ARG=""
if docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q '"nvidia"'; then
  NVIDIA_RUNTIME_ARG="--runtime=nvidia"
fi

start_stage_container() {
  docker rm -f photo-pipeline-stage >/dev/null 2>&1 || true
  # shellcheck disable=SC2086
  docker run -d --restart unless-stopped --name photo-pipeline-stage \
    $NVIDIA_RUNTIME_ARG \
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
  sleep 1
done
if [ "$GPU_OK" != "1" ]; then
  say "CUDA not visible in container; refreshing CDI + recreating container"
  nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml >/dev/null 2>&1 || true
  systemctl restart docker || true
  sleep 3
  start_stage_container
  for i in $(seq 1 15); do
    if gpu_visible; then GPU_OK=1; break; fi
    sleep 1
  done
fi
if [ "$GPU_OK" = "1" ]; then
  say "CUDA visible in container: $(docker exec photo-pipeline-stage nvidia-smi -L 2>/dev/null | head -1)"
else
  say "ERROR: CUDA NOT visible in container; refusing to mark ready"
  docker logs --tail 40 photo-pipeline-stage || true
  exit 1
fi

for i in $(seq 1 30); do
  if curl -fsS --max-time 2 http://127.0.0.1:8789/health >/dev/null 2>&1; then
    say "stage service healthy"
    date -u +%Y-%m-%dT%H:%M:%SZ > /opt/pp-ready
    say "READY"
    exit 0
  fi
  sleep 1
done
say "ERROR: stage service did not become healthy"
docker logs --tail 60 photo-pipeline-stage || true
exit 1
