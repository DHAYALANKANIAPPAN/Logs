#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../infra/scripts/common.sh"
api=${AUTOHEAL_API_URL:-http://127.0.0.1:8000/api/v1}
llm=${LLM_ENABLED:-false}
[[ $llm == true || $llm == false ]] || { echo 'LLM_ENABLED must be true or false' >&2; exit 1; }

get() { curl -fsS --max-time 12 "$api$1"; }
post() { curl --fail-with-body -sS --max-time 100 -X POST -H 'Content-Type: application/json' -d "$2" "$api$1"; }

if (($#)); then
  scenarios=("$@")
else
  scenarios=(bad_release_crash readiness_failure memory_leak)
fi
settings=$(jq -n --argjson llm "$llm" '{autoheal_enabled:true,dry_run:false,require_approval:false,llm_enabled:$llm}')
post /settings "$settings" >/dev/null
catalog=$(get /simulate/scenarios)

for scenario in "${scenarios[@]}"; do
  item=$(jq -ce --arg id "$scenario" '.[] | select(.id == $id)' <<<"$catalog")
  target=$(jq -r .target <<<"$item")
  rule=$(jq -r .expected_detection <<<"$item")
  action=$(jq -r .expected_action <<<"$item")
  detection_timeout=60
  healing_timeout=180
  if [[ $action == escalate_to_dev ]]; then terminal=escalated; else terminal=resolved; fi
  if [[ $scenario == cpu_stress ]]; then
    terminal=escalated
    detection_timeout=320
    healing_timeout=220
  fi
  post /simulate/reset '{}' >/dev/null
  old=$(get /incidents | jq -c '[.[].id]')
  started=$(date +%s)
  post /simulate "$(jq -n --arg scenario "$scenario" --arg target "$target" '{scenario:$scenario,target_app:$target}')" >/dev/null
  printf 'RUN   %s (LLM_ENABLED=%s)\n' "$scenario" "$llm"
  deadline=$((SECONDS + detection_timeout))
  incident_id=''
  until [[ -n $incident_id ]]; do
    if ((SECONDS >= deadline)); then
      printf 'FAIL  %s detection exceeded %ss\n' "$scenario" "$detection_timeout" >&2
      get /incidents | jq '[.[0:4][] | {id, app, status, signal, outcome_reason}]' >&2
      exit 1
    fi
    incident_id=$(get /incidents | jq -r --arg target "$target" --arg rule "$rule" --argjson old "$old" '
      first(.[] | select(.workload_id == $target and .signal.rule_id == $rule and (.id as $id | $old | index($id) | not))) | .id // empty
    ')
    [[ -n $incident_id ]] || sleep 2
  done
  deadline=$((SECONDS + healing_timeout))
  while :; do
    incident=$(get "/incidents/$incident_id")
    status=$(jq -r .status <<<"$incident")
    [[ $status == "$terminal" ]] && break
    if [[ $status == resolved || $status == escalated || $status == failed ]] || ((SECONDS >= deadline)); then
      printf 'FAIL  %s expected %s, got %s\n' "$scenario" "$terminal" "$status" >&2
      jq '{id, status, diagnosis, judge, verification, outcome_reason}' <<<"$incident" >&2
      exit 1
    fi
    sleep 3
  done
  jq -e --arg action "$action" --arg terminal "$terminal" '
    .diagnosis.action_type == $action and .judge != null and any(.hooks[]; .phase == "post_heal") and
    (if $terminal == "resolved" then
      .verified == true and .executed_action == $action and any(.hooks[]; .phase == "pre_heal") and
      .verification.status == "passed" and (.verification.checks | length) == 4
    else (.outcome_reason | length) > 0 end)
  ' <<<"$incident" >/dev/null || { jq . <<<"$incident" >&2; exit 1; }
  if [[ $scenario == cpu_stress ]]; then
    jq -e '.executed_action == "scale_up" and .verification.status == "failed"' <<<"$incident" >/dev/null
  fi
  if [[ ${REQUIRE_AI:-false} == true ]]; then
    jq -e '.diagnosis.source == "ai" and .judge.source == "ai"' <<<"$incident" >/dev/null
  elif [[ $llm == false || ${REQUIRE_FALLBACK:-false} == true ]]; then
    jq -e '.diagnosis.source == "rule_fallback" and .judge.source == "policy_fallback"' <<<"$incident" >/dev/null
  fi
  detected=$(jq -r '.detected_at | sub("\\.[0-9]+Z$";"Z") | fromdateiso8601' <<<"$incident")
  printf 'PASS  %s: id=%s detect=%ss heal=%s action=%s diagnosis=%s judge=%s status=%s\n' \
    "$scenario" "$incident_id" "$((detected - started))" "$(jq -r 'if .time_to_heal_seconds then "\(.time_to_heal_seconds)s" else "—" end' <<<"$incident")" \
    "$action" "$(jq -r '.diagnosis.source' <<<"$incident")" "$(jq -r '.judge.source' <<<"$incident")" "$status"
  if [[ $scenario == memory_leak ]]; then
    get /apps | jq -e --arg target "$target" 'any(.[]; .id == $target)' >/dev/null
    printf 'PASS  %s auto-discovered from live telemetry\n' "$target"
  fi
done
