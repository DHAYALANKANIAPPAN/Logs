#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../infra/scripts/common.sh"
api=${AUTOHEAL_API_URL:-http://127.0.0.1:8000/api/v1}
get() { curl -fsS --max-time 12 "$api$1"; }

get /health | jq -e '
  .backend == "ok" and .prometheus == "ok" and .loki == "ok" and .cluster == "ok" and
  (.groq | IN("ok", "disabled", "unconfigured", "unreachable"))
' >/dev/null
printf 'PASS  Backend, Prometheus, Loki and Kubernetes reachable (Groq: %s)\n' "$(get /health | jq -r .groq)"

get /apps | jq -e 'any(.[]; .name == "podinfo" and .namespace == "demo" and .pods.total == 2)' >/dev/null
printf 'PASS  Podinfo discovered from telemetry\n'
get /stats | jq -e '(.apps_total | type) == "number" and (.autoheal_enabled | type) == "boolean"' >/dev/null
printf 'PASS  Dashboard stats match contract\n'
diff -q <(curl -fsS --max-time 12 "${api%/api/v1}/openapi.json" | jq -S .) <(jq -S . docs/openapi.json)
printf 'PASS  Live OpenAPI matches exported contract\n'
