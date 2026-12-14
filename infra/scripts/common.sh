#!/usr/bin/env bash
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$ROOT"
export PATH="$ROOT/.local/bin:$PATH"
if [[ -z ${KUBECONFIG:-} && -r .local/kubeconfig ]]; then
  export KUBECONFIG="$ROOT/.local/kubeconfig"
fi
