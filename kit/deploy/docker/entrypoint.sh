#!/usr/bin/env bash
# Start the staging HTTP API inside the container.
# Contract matches kit/tools/stage_service.py: /health, /stage, /daily-batch,
# /daily-batch/raw, /daily-batches, /api/logs.
set -euo pipefail

export PIPELINE_STAGE_AI="${PIPELINE_STAGE_AI:-0}"
export PIPELINE_STAGE_TRACE="${PIPELINE_STAGE_TRACE:-/data/stage_service.trace.jsonl}"
export PIPELINE_STAGE_LOG="${PIPELINE_STAGE_LOG:-/data/stage_service.log}"
export PIPELINE_DAILY_INCOMING="${PIPELINE_DAILY_INCOMING:-/data/daily-incoming}"
export PIPELINE_BATCH_OUT="${PIPELINE_BATCH_OUT:-/data/batch-results}"
export PIPELINE_BATCH_AUTO="${PIPELINE_BATCH_AUTO:-1}"
export REMBG_HOME="${REMBG_HOME:-/models}"
export U2NET_HOME="${U2NET_HOME:-/models/models}"
mkdir -p "$(dirname "$PIPELINE_STAGE_TRACE")" "$PIPELINE_DAILY_INCOMING" "$PIPELINE_BATCH_OUT"

exec python3 /app/kit/tools/stage_service.py \
  --host 0.0.0.0 \
  --port "${PORT:-8789}" \
  --token "${STAGE_TOKEN:-}" \
  --no-ai \
  "$@"
