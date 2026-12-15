#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"

env_mode="docker"
llm_mode="on"
scenarios="crash,leak,errors"
keep_flag=""
saas_url="${AUTOHEAL_API_URL:-http://127.0.0.1:8000}"
break_key="false"

while (($#)); do
  case "$1" in
    --env) env_mode=$2; shift 2 ;;
    --llm) llm_mode=$2; shift 2 ;;
    --scenarios) scenarios=$2; shift 2 ;;
    --keep) keep_flag="--keep"; shift ;;
    --saas-url) saas_url=$2; shift 2 ;;
    --break-key) break_key="true"; shift ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [[ ! -x .venv/bin/python ]]; then
  echo "Run make setup first." >&2
  exit 1
fi

if [[ $env_mode == "docker" ]]; then
  docker build -q -t autoheal/agent:dev "$ROOT/connector/agent" >/dev/null
fi

if [[ $break_key == "true" ]]; then
  echo "INFO  Starting temporary backend with deliberately invalid GROQ_API_KEY on :8011"
  mkdir -p "$ROOT/data"
  tmp_data=$(mktemp -d)
  AUTOHEAL_PUBLIC_URL="http://host.docker.internal:8011" AUTOHEAL_PORT=8011 AUTOHEAL_DATA_DIR="$tmp_data" GROQ_API_KEY="deliberately-invalid-demo-key" LLM_ENABLED=true \
    PYTHONPATH="$ROOT:$ROOT/agents" .venv/bin/python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8011 --workers 1 --no-access-log \
    >"$ROOT/data/break-key-backend.log" 2>&1 &
  bk_pid=$!
  trap 'kill "$bk_pid" 2>/dev/null || true; wait "$bk_pid" 2>/dev/null || true; rm -rf "$tmp_data"' EXIT
  for _ in {1..30}; do
    if curl -fsS http://127.0.0.1:8011/health >/dev/null 2>&1; then break; fi
    sleep 1
  done
  saas_url="http://127.0.0.1:8011"
fi

cmd=(.venv/bin/python "$ROOT/scripts/lib/real_client_runner.py" --env "$env_mode" --llm "$llm_mode" --scenarios "$scenarios" --saas-url "$saas_url")
if [[ -n $keep_flag ]]; then
  cmd+=("$keep_flag")
fi
exec "${cmd[@]}"
