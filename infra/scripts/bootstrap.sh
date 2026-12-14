#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
umask 077
if [[ -z ${KUBECONFIG:-} || $KUBECONFIG == "$ROOT/.local/kubeconfig" ]]; then
  if ! command -v k3d >/dev/null; then
    echo 'Install k3d or set KUBECONFIG to a dedicated K3s demo cluster.' >&2
    exit 1
  fi
  mkdir -p .local
  if ! k3d cluster list --no-headers | awk '$1 == "autoheal-demo" {found=1} END {exit !found}'; then
    k3d cluster create autoheal-demo --image rancher/k3s:v1.32.5-k3s1 \
      --api-port 127.0.0.1:0 --no-lb --k3s-arg '--disable=traefik@server:0' \
      --kubeconfig-update-default=false --kubeconfig-switch-context=false --wait
  fi
  k3d kubeconfig get autoheal-demo > .local/kubeconfig
  export KUBECONFIG="$ROOT/.local/kubeconfig"
  # With --no-lb, k3d v5.8.3 keeps port 0 in the generated config.
  api_address=$(docker port k3d-autoheal-demo-server-0 6443/tcp)
  kubectl config set-cluster k3d-autoheal-demo --server="https://$api_address" >/dev/null
fi
kubectl --request-timeout=10s get --raw=/readyz
export HELM_CONFIG_HOME="$ROOT/.local/helm/config"
export HELM_CACHE_HOME="$ROOT/.local/helm/cache"
export HELM_DATA_HOME="$ROOT/.local/helm/data"
helm repo add grafana https://grafana.github.io/helm-charts
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add podinfo https://stefanprodan.github.io/podinfo
helm upgrade --install loki grafana/loki-stack --version 2.10.2 -n monitoring --create-namespace \
  -f infra/helm/loki-stack-values.yaml --wait --timeout 5m
helm upgrade --install kps prometheus-community/kube-prometheus-stack --version 75.15.1 -n monitoring \
  -f infra/helm/kps-values.yaml --wait --timeout 15m
helm upgrade --install podinfo podinfo/podinfo --version 6.9.2 -n demo --create-namespace \
  -f infra/helm/podinfo-values.yaml --wait --timeout 4m
kubectl rollout status deployment/podinfo -n demo --timeout=180s
if [[ $KUBECONFIG == "$ROOT/.local/kubeconfig" ]]; then
  for image in docker.io/library/busybox:1.37.0 docker.io/polinux/stress:1.0.4; do
    if ! docker exec k3d-autoheal-demo-server-0 crictl inspecti "$image" >/dev/null 2>&1; then
      docker exec k3d-autoheal-demo-server-0 crictl pull "$image" ||
        printf 'WARN  Could not warm %s. Kubernetes will retry on demand.\n' "$image" >&2
    fi
  done
fi
