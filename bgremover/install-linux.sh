#!/usr/bin/env bash
# Install the Batch Background Remover dependencies without starting the server.
# Use run.sh to start it. Works on Linux, WSL, and an Ubuntu VM.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$here/run.sh" --install-only "$@"
