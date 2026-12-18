#!/usr/bin/env bash
# Create a single L4 GPU VM for the Photo Pipeline stage service.
# Usage: STAGE_TOKEN=<secret> kit/deploy/gcp/provision-vm.sh
# Optional env: PROJECT, ZONE, INSTANCE, MACHINE_TYPE, GPU_TYPE, IMAGE_FAMILY,
#               IMAGE_PROJECT, DISK_SIZE_GB, REPO_URL, PROVISIONING_MODEL,
#               TAILSCALE_AUTHKEY, ACTION=create|status|stop|start|delete
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="${PROJECT:-swedemom}"
ZONE="${ZONE:-us-central1-a}"
INSTANCE="${INSTANCE:-photo-pipeline-l4}"
MACHINE_TYPE="${MACHINE_TYPE:-g2-standard-4}"
GPU_TYPE="${GPU_TYPE:-nvidia-l4}"
GPU_COUNT="${GPU_COUNT:-1}"
IMAGE_FAMILY="${IMAGE_FAMILY:-common-cu129-ubuntu-2204-nvidia-580}"
IMAGE_PROJECT="${IMAGE_PROJECT:-deeplearning-platform-release}"
DISK_SIZE_GB="${DISK_SIZE_GB:-100}"
REPO_URL="${REPO_URL:-https://github.com/quirps/Photo-Pipeline.git}"
PROVISIONING_MODEL="${PROVISIONING_MODEL:-}"
ACTION="${1:-create}"

case "$ACTION" in
  status)
    gcloud compute instances describe "$INSTANCE" --project "$PROJECT" --zone "$ZONE" \
      --format='table(name,status,machineType.basename(),networkInterfaces[0].accessConfigs[0].natIP)'
    exit 0
    ;;
  stop)
    gcloud compute instances stop "$INSTANCE" --project "$PROJECT" --zone "$ZONE" --quiet
    exit 0
    ;;
  start)
    gcloud compute instances start "$INSTANCE" --project "$PROJECT" --zone "$ZONE" --quiet
    exit 0
    ;;
  delete)
    gcloud compute instances delete "$INSTANCE" --project "$PROJECT" --zone "$ZONE" --quiet
    exit 0
    ;;
  create) ;;
  *) echo "usage: $0 [create|status|stop|start|delete]" >&2; exit 2 ;;
esac

if [[ -z "${STAGE_TOKEN:-}" ]]; then
  echo "set STAGE_TOKEN (shared secret for X-Stage-Token)" >&2
  exit 2
fi

gcloud compute instances describe "$INSTANCE" --project "$PROJECT" --zone "$ZONE" >/dev/null 2>&1 \
  && { echo "instance $INSTANCE already exists in $ZONE"; exit 1; }

CREATE_ARGS=(
  --project "$PROJECT"
  --zone "$ZONE"
  --machine-type "$MACHINE_TYPE"
  --accelerator "type=${GPU_TYPE},count=${GPU_COUNT}"
  --maintenance-policy TERMINATE
  --image-family "$IMAGE_FAMILY"
  --image-project "$IMAGE_PROJECT"
  --boot-disk-size "${DISK_SIZE_GB}GB"
  --boot-disk-type pd-balanced
  --scopes cloud-platform
  --tags photo-pipeline-l4
  --metadata "stage-token=${STAGE_TOKEN},repo-url=${REPO_URL},tailscale-auth-key=${TAILSCALE_AUTHKEY:-}"
  --metadata-from-file "startup-script=${HERE}/startup.sh"
  --format='table(name,status,networkInterfaces[0].accessConfigs[0].natIP)'
)
if [[ -n "$PROVISIONING_MODEL" ]]; then
  CREATE_ARGS+=(--provisioning-model "$PROVISIONING_MODEL")
else
  CREATE_ARGS+=(--restart-on-failure)
fi

gcloud compute instances create "$INSTANCE" "${CREATE_ARGS[@]}"

cat <<EOF
Next:
  gcloud compute ssh ${INSTANCE} --project ${PROJECT} --zone ${ZONE} --command 'sudo tail -n 40 /var/log/pp-stage-startup.log'
  # Tailscale (hostname ${INSTANCE}): http://${INSTANCE}.<tailnet>.ts.net:8789
  # or SSH tunnel: gcloud compute ssh ${INSTANCE} --project ${PROJECT} --zone ${ZONE} -- -N -L 8789:127.0.0.1:8789
  # then run validation against http://127.0.0.1:8789 with STAGE_TOKEN
Stop when idle:  $0 stop
Delete forever:  $0 delete
EOF
