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
kubectl apply -f external-pharma/k8s/catalog.yaml
kubectl -n pharma-demo rollout status deployment/pharma-catalog --timeout=120s
