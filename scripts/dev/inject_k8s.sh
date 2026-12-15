#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
source "$ROOT/infra/scripts/common.sh"

usage() {
  echo "Usage: $0 <bad_release|bad_image|memleak|cpu_stress|reset> [namespace]" >&2
  exit 1
}

action=${1:-}
ns=${2:-demo}
[[ -n $action ]] || usage

case "$action" in
  bad_release)
    kubectl -n "$ns" patch deployment/podinfo --type=json --patch '[
      {"op":"add","path":"/spec/template/spec/containers/0/image","value":"busybox:1.37.0"},
      {"op":"add","path":"/spec/template/spec/containers/0/command","value":["sh","-c"]},
      {"op":"add","path":"/spec/template/spec/containers/0/args","value":["echo '\''FATAL: invalid configuration: missing DATABASE_URL'\'' >&2; exit 1"]}
    ]'
    ;;
  bad_image)
    kubectl -n "$ns" patch deployment/podinfo --type=json --patch '[
      {"op":"add","path":"/spec/template/spec/containers/0/image","value":"ghcr.io/stefanprodan/podinfo:autoheal-missing-tag"}
    ]'
    ;;
  memleak)
    kubectl -n "$ns" apply -f "$ROOT/scripts/dev/manifests/memleak.yaml"
    ;;
  cpu_stress)
    kubectl -n "$ns" apply -f "$ROOT/scripts/dev/manifests/cpu-stress.yaml"
    ;;
  reset)
    kubectl -n "$ns" delete -f "$ROOT/scripts/dev/manifests/memleak.yaml" --ignore-not-found
    kubectl -n "$ns" delete -f "$ROOT/scripts/dev/manifests/cpu-stress.yaml" --ignore-not-found
    helm upgrade --install podinfo podinfo/podinfo --version 6.9.2 -n "$ns" \
      -f "$ROOT/infra/helm/podinfo-values.yaml" --wait --timeout 2m
    ;;
  *)
    usage
    ;;
esac
