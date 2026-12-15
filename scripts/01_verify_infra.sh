#!/usr/bin/env bash
set -uo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../infra/scripts/common.sh"
grafana="http://127.0.0.1:${AUTOHEAL_GRAFANA_PORT:-3000}"
failed=0
check() {
  local name=$1
  shift
  if "$@"; then printf 'PASS  %s\n' "$name"
  else printf 'FAIL  %s\n' "$name"; failed=1; fi
}
pods_ready() {
  kubectl --request-timeout=8s get pods -n "$1" -o json | jq -e '
    [.items[] | select(.metadata.deletionTimestamp == null)] |
    length > 0 and all(.[]; .status.phase == "Succeeded" or
      (.status.phase == "Running" and any(.status.conditions[]?; .type == "Ready" and .status == "True")))
  ' >/dev/null
}
get() { curl -fsS --max-time 8 "$@"; }
metric() {
  get --get http://127.0.0.1:9090/api/v1/query --data-urlencode "query=$1" |
    jq -e '.status == "success" and (.data.result | length > 0)' >/dev/null
}
loki_labels() {
  get http://127.0.0.1:3100/loki/api/v1/labels |
    jq -e '.data | contains(["namespace","pod","container"])' >/dev/null
}
podinfo_logs() {
  get --get http://127.0.0.1:3100/loki/api/v1/query_range \
    --data-urlencode 'query={namespace="demo",container="podinfo"}' \
    --data-urlencode 'limit=1' |
    jq -e '.status == "success" and (.data.result | length > 0)' >/dev/null
}
grafana_loki() {
  local password
  password=$(kubectl --request-timeout=8s -n monitoring get secret autoheal-grafana -o jsonpath='{.data.admin-password}' | base64 -d)
  [[ -n $password ]] &&
    get -u "admin:$password" "$grafana/api/datasources" |
    jq -e 'any(.[]; .name == "Loki" and .type == "loki")' >/dev/null
}
check 'Monitoring pods ready' pods_ready monitoring
check 'Demo pods ready' pods_ready demo
check 'Loki ready' get -o /dev/null http://127.0.0.1:3100/ready
check 'Prometheus has scrape targets' metric up
check 'Loki has namespace, pod and container labels' loki_labels
check 'Podinfo logs queryable' podinfo_logs
check 'Podinfo request metrics' metric 'http_requests_total{namespace="demo"}'
check 'Deployment replica metrics' metric kube_deployment_spec_replicas
check 'cAdvisor working-set metrics' metric 'container_memory_working_set_bytes{namespace="demo",container!=""}'
check 'Grafana health' get -o /dev/null "$grafana/api/health"
check 'Grafana Loki datasource' grafana_loki
exit "$failed"
