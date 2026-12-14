#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
source infra/scripts/common.sh
failed=0

check() {
  local label=$1
  shift
  local result
  if result=$("$@" 2>&1); then
    printf 'PASS  %s%s\n' "$label" "${result:+ ($result)}"
  else
    printf 'FAIL  %s%s\n' "$label" "${result:+ ($result)}"
    failed=1
  fi
}

find_tool() {
  command -v "$1" || { printf '%s\n' 'command not found'; return 1; }
}

check_python() {
  if ! command -v python3 >/dev/null; then
    printf '%s\n' 'command not found'
    return 1
  fi
  python3 -c 'import sys; print(sys.version.split()[0]); sys.exit(sys.version_info < (3, 11))'
}

check_node() {
  if ! command -v node >/dev/null; then
    printf '%s\n' 'command not found'
    return 1
  fi
  node -e 'console.log(process.version); process.exit(Number(process.versions.node.split(".")[0]) < 18 ? 1 : 0)'
}

check_cluster() {
  if ! command -v kubectl >/dev/null; then
    printf '%s\n' 'requires kubectl'
    return 1
  fi
  kubectl --request-timeout=5s get --raw=/readyz
}

check kubectl find_tool kubectl
check Helm find_tool helm
check 'Python 3.11+' check_python
check 'Node 18+' check_node
check curl find_tool curl
check jq find_tool jq
check 'Kubernetes API readiness' check_cluster

if [[ -f .env ]] && awk '
  /^[[:space:]]*(export[[:space:]]+)?GROQ_API_KEY[[:space:]]*=/ {
    value = substr($0, index($0, "=") + 1)
    gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
    if (value != "" && value != "\"\"" && value != "\047\047" && value !~ /^#/) found = 1
  }
  END { exit !found }
' .env; then
  printf '%s\n' 'PASS  GROQ_API_KEY is configured in .env'
else
  printf '%s\n' 'WARN  GROQ_API_KEY is missing from .env; rule fallback can run without it'
fi

exit "$failed"
