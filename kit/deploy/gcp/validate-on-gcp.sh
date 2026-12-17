#!/usr/bin/env bash
# One-shot local orchestration for L4 validation from Windows/WSL/macOS:
#   1. provision VM (or reuse)  2. wait for startup ready  3. SSH tunnel
#   4. run the 150-image validation set through the tunnel
#   5. compare against the frozen local baseline  6. optionally delete VM.
# Usage:
#   STAGE_TOKEN=secret kit/deploy/gcp/validate-on-gcp.sh --local-report validation/gcp-150/out-local/results.jsonl --delete
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
PROJECT="${PROJECT:-swedemom}"
ZONE="${ZONE:-us-central1-a}"
INSTANCE="${INSTANCE:-photo-pipeline-l4}"
DELETE=0
RUN_LOCAL=0
OUT="${OUT:-$ROOT/validation/gcp-150/out-gcp-l4}"
LOCAL_OUT="${LOCAL_OUT:-$ROOT/validation/gcp-150/out-local}"
TUNNEL_PORT="${TUNNEL_PORT:-18789}"
PYTHON="${PYTHON:-python}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --delete) DELETE=1; shift ;;
    --local-report) LOCAL_OUT="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --port) TUNNEL_PORT="$2"; shift 2 ;;
    --skip-provision) SKIP_PROVISION=1; shift ;;
    *) echo "unknown arg $1" >&2; exit 2 ;;
  esac
done
: "${STAGE_TOKEN:?set STAGE_TOKEN}"
: "${SKIP_PROVISION:=0}"

if [[ "$SKIP_PROVISION" != "1" ]]; then
  "$HERE/provision-vm.sh" create || true
fi

echo "[gcp] waiting for startup /opt/pp-ready ..."
deadline=$(( $(date +%s) + 900 ))
until gcloud compute ssh "$INSTANCE" --project "$PROJECT" --zone "$ZONE" \
  --command 'test -f /opt/pp-ready' >/dev/null 2>&1; do
  now=$(date +%s)
  if (( now > deadline )); then
    echo "[gcp] startup timeout; last log:" >&2
    gcloud compute ssh "$INSTANCE" --project "$PROJECT" --zone "$ZONE" \
      --command 'sudo tail -n 60 /var/log/pp-stage-startup.log' || true
    exit 1
  fi
  echo "[gcp] waiting $(( deadline - now ))s remaining"
  sleep 15
done
echo "[gcp] VM ready"

gcloud compute ssh "$INSTANCE" --project "$PROJECT" --zone "$ZONE" \
  -- -N -L "${TUNNEL_PORT}:127.0.0.1:8789" &
TUNNEL_PID=$!
cleanup() { kill "$TUNNEL_PID" 2>/dev/null || true; }
trap cleanup EXIT
for i in $(seq 1 30); do
  if curl -fsS --max-time 3 "http://127.0.0.1:${TUNNEL_PORT}/health" >/dev/null 2>&1; then
    echo "[gcp] tunnel healthy on ${TUNNEL_PORT}"
    break
  fi
  sleep 2
done
curl -fsS "http://127.0.0.1:${TUNNEL_PORT}/health"; echo

cd "$ROOT"
"$PYTHON" kit/tools/e2e/gcp_validate_run.py \
  --base-url "http://127.0.0.1:${TUNNEL_PORT}" \
  --token "$STAGE_TOKEN" \
  --out "$OUT" \
  --workers "${WORKERS:-2}" \
  --timeout "${HTTP_TIMEOUT:-180}"
"$PYTHON" kit/tools/e2e/gcp_validate_compare.py \
  --local "$LOCAL_OUT" \
  --remote "$OUT" \
  --out "$ROOT/validation/gcp-150/compare-gcp-l4.json" \
  --md "$ROOT/validation/gcp-150/compare-gcp-l4.md" \
  --eval-workers "${EVAL_WORKERS:-4}" || true

if [[ "$DELETE" == "1" ]]; then
  "$HERE/provision-vm.sh" delete
fi
