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
run 'Unit & integration tests' .venv/bin/pytest -q
run 'Frontend build' npm --prefix frontend run build
run 'Frontend lint' npm --prefix frontend run lint
run 'Frontend tests' npm --prefix frontend test
run 'Docker real test (crash)' bash scripts/run_real_client_test.sh --env docker --scenarios crash --llm off

printf '\n%-30s %s\n' 'Check' 'Result'
for i in "${!labels[@]}"; do
  printf '%-30s %s\n' "${labels[i]}" "${results[i]}"
done
exit "$failed"
