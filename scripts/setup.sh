#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../infra/scripts/common.sh"
infra/scripts/install-tools.sh
if [[ ! -x .venv/bin/python ]]; then
  "${AUTOHEAL_PYTHON:-python3}" -m venv .venv
fi
.venv/bin/python -m pip install --cache-dir .local/pip-cache -r backend/requirements.txt
npm --prefix frontend ci --cache "$ROOT/.local/npm-cache" --no-audit --no-fund
