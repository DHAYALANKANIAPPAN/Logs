#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
mkdir -p data
if [[ -f data/forward.pid ]] && kill -0 "$(cat data/forward.pid)" 2>/dev/null; then
  echo 'Demo telemetry forwarding is already running.'
  exit 0
fi
printf '%s\n' "$$" > data/forward.pid
workers=()
forward() {
  local child
  trap 'kill "$child" 2>/dev/null || true; wait "$child" 2>/dev/null || true; exit' TERM INT
  while :; do
    kubectl "$@" &
    child=$!
    wait "$child" || true
    sleep 2
  done
}
cleanup() {
  if (("${#workers[@]}")); then
    kill "${workers[@]}" 2>/dev/null || true
    wait "${workers[@]}" 2>/dev/null || true
  fi
  : > data/forward.pid
}
trap 'exit 0' TERM INT
trap cleanup EXIT
forward -n monitoring port-forward svc/autoheal-grafana "${AUTOHEAL_GRAFANA_PORT:-3000}:80" > data/grafana-forward.log 2>&1 & workers+=("$!")
forward -n monitoring port-forward svc/autoheal-monitoring-prometheus 9090:9090 > data/prometheus-forward.log 2>&1 & workers+=("$!")
forward -n monitoring port-forward svc/loki 3100:3100 > data/loki-forward.log 2>&1 & workers+=("$!")
forward proxy --address=127.0.0.1 --port=8001 > data/kube-proxy.log 2>&1 & workers+=("$!")
wait
