#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

case "$(uname -s):$(uname -m)" in
  Linux:x86_64) arch=amd64 ;;
  Linux:aarch64) arch=arm64 ;;
  *) echo 'Use Linux or WSL2 on amd64 or arm64, or install kubectl, Helm and k3d manually.' >&2; exit 1 ;;
esac
mkdir -p .local/bin
download() { curl -fLSs --retry 2 --connect-timeout 20 "$1" -o "$2"; }
verify() {
  local digest=$1 file=$2
  [[ $digest =~ ^[0-9a-f]{64}$ ]]
  printf '%s  %s\n' "$digest" "$file" | sha256sum --check --status
}
if ! command -v kubectl >/dev/null; then
  url="https://dl.k8s.io/release/v1.32.5/bin/linux/$arch/kubectl"
  download "$url" .local/kubectl.download
  download "$url.sha256" .local/kubectl.sha256
  verify "$(cat .local/kubectl.sha256)" .local/kubectl.download
  install -m 755 .local/kubectl.download .local/bin/kubectl
fi
if ! command -v helm >/dev/null; then
  archive="helm-v3.19.0-linux-$arch.tar.gz"
  download "https://get.helm.sh/$archive" ".local/$archive"
  download "https://get.helm.sh/$archive.sha256" ".local/$archive.sha256"
  verify "$(awk '{print $1}' ".local/$archive.sha256")" ".local/$archive"
  tar -xzf ".local/$archive" -C .local/bin --strip-components=1 "linux-$arch/helm"
fi
if [[ -z ${KUBECONFIG:-} ]] && ! command -v k3d >/dev/null; then
  base=https://github.com/k3d-io/k3d/releases/download/v5.8.3
  download "$base/k3d-linux-$arch" .local/k3d.download
  download "$base/checksums.txt" .local/k3d.checksums
  verify "$(awk -v name="k3d-linux-$arch" '$2 == name {print $1}' .local/k3d.checksums)" .local/k3d.download
  install -m 755 .local/k3d.download .local/bin/k3d
fi
