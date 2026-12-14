#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
if [[ -s data/forward.pid ]]; then
  pid=$(cat data/forward.pid)
  if [[ $pid =~ ^[0-9]+$ && -r /proc/$pid/cmdline ]] &&
    [[ $(tr '\0' ' ' < "/proc/$pid/cmdline") == *infra/scripts/port_forward.sh* ]]; then
    kill "$pid"
  fi
fi
if [[ ${1:-} == --delete-local-cluster ]]; then
  k3d cluster delete autoheal-demo
  if [[ -e .local/kubeconfig ]]; then
    mv .local/kubeconfig .local/kubeconfig.deleted
  fi
fi
