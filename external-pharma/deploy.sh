#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../infra/scripts/common.sh"
[[ -s external-pharma/data/catalog.sqlite ]] || {
  echo 'Import the authenticated Kaggle catalog with python3 external-pharma/import_kaggle.py.' >&2
  exit 1
}
[[ $(kubectl config current-context) == k3d-autoheal-demo ]] || {
  echo 'Set KUBECONFIG to the dedicated k3d-autoheal-demo context.' >&2
  exit 1
}
docker build -t pharma-catalog:kaggle external-pharma
k3d image import pharma-catalog:kaggle -c autoheal-demo
if docker image inspect icr.io/ibm-messaging/mq:latest >/dev/null 2>&1; then
  if ! docker exec k3d-autoheal-demo-server-0 ctr --namespace k8s.io images ls -q | grep -qx 'icr.io/ibm-messaging/mq:latest'; then
    docker save --platform linux/amd64 icr.io/ibm-messaging/mq:latest \
      | docker exec -i k3d-autoheal-demo-server-0 ctr --namespace k8s.io image import --platform linux/amd64 -
  fi
  kubectl apply -f external-pharma/k8s/ibm-mq.yaml
fi
kubectl apply -f external-pharma/k8s/catalog.yaml
kubectl -n pharma-demo rollout status deployment/pharma-catalog --timeout=120s
if kubectl -n pharma-demo get deployment ibm-mq >/dev/null 2>&1; then
  kubectl -n pharma-demo rollout status deployment/ibm-mq --timeout=180s
fi
