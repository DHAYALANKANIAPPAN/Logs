#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../infra/scripts/common.sh"
if [[ ! -x .venv/bin/python ]]; then
  echo 'Run make setup to install Python dependencies.' >&2
  exit 1
fi
export PYTHONPATH="$ROOT:$ROOT/agents${PYTHONPATH:+:$PYTHONPATH}"
exec .venv/bin/python -m uvicorn backend.app.main:app --host "${AUTOHEAL_HOST:-0.0.0.0}" --port "${AUTOHEAL_PORT:-8000}" --workers 1 --no-access-log
