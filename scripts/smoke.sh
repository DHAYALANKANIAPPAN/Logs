#!/usr/bin/env bash
set -uo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../infra/scripts/common.sh"
labels=()
results=()
failed=0
run() {
  local title=$1
  shift
  printf '\n%s\n' "$title"
  labels+=("$title")
  if "$@"; then
    results+=(PASS)
  else
    results+=(FAIL)
    failed=1
  fi
}
run 'Preflight' scripts/00_preflight.sh
run 'Infrastructure' scripts/01_verify_infra.sh
run 'Backend API' scripts/02_verify_backend.sh
run 'Bad release end-to-end' scripts/03_e2e_chaos.sh bad_release_crash
run 'Frontend build' npm --prefix frontend run build
printf '\n%-27s %s\n' 'Check' 'Result'
for i in "${!labels[@]}"; do
  printf '%-27s %s\n' "${labels[i]}" "${results[i]}"
done
exit "$failed"
