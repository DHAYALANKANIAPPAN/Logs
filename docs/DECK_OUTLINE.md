# Autoheal demo deck

## 1. From alert to verified recovery

- Present Autoheal as a Kubernetes observability and remediation prototype.
- Follow one failed rollout from detection to verified recovery.
- Introduce traceability as the demo's core requirement.

Visual — overview with healthy Podinfo replicas.

## 2. The cost of manual recovery

- Detection, triage, authorization and verification draw on different tools.
- The first alert rarely captures the deployment context needed for a decision.
- Track time to detect and time to heal separately.

Visual — incident timeline highlighting the two timing intervals.

## 3. Deploy alongside customer workloads

- Discover workloads through Kubernetes telemetry as they arrive.
- Collect existing stdout and metrics without application changes.
- Relate pod-level failures to the owning workload.

Visual — system diagram from the architecture document.

## 4. Build a useful evidence bundle

- Prometheus supplies workload state, restart counters and saturation signals.
- Loki supplies bounded, redacted log excerpts.
- Rollout revisions and image identities inform the diagnosis.

Visual — signal and evidence panel from a bad release.

## 5. One incident through the pipeline

- Correlate the rule, recent logs and workload state.
- Propose a typed action from the AI or the rule playbook.
- Publish the decision and progress as the pipeline runs.

Visual — incident pipeline strip and agent graph.

## 6. Bound the blast radius

- The policy checks namespaces, resource caps and action limits.
- The judge reviews the proposal inside those bounds.
- The audit and pre-change snapshot preserve the reason for the change.

Visual — Judge verdict and pre-heal audit timeline.

## 7. Verify every executed change

- Check availability and new restarts.
- Re-evaluate the originating rule and look for fresh matching errors.
- Record a verified resolution or escalate with the evidence.

Visual — live verification checklist and outcome banner.

## 8. Demonstrate the full loop

- Trigger a bad Podinfo release and follow its rollback.
- Trigger the memory scenario and show the newly discovered workload.
- Show a rule fallback and the error-spike escalation.

Visual — Chaos lab and live incident feed.

## 9. Report measured outcomes

- With LLM off, detection and verified healing took 37 s and 25.09 s for rollback, 42 s and 26.24 s for readiness restart, and 19 s and 23.48 s for the memory increase.
- With LLM enabled and Groq returning HTTP 401, the same three scenarios verified in 25.45 s, 26.64 s and 24.42 s after detection. Each used rule diagnosis and policy review.
- The HTTP 5xx spike was detected in 24 s and escalated. Show the explanation and audit entry from the live incident.
- The unavailable image tag rolled back and verified in 24.92 s after detection. The CPU case stopped after two scale-ups when verification still found saturation.

Visual — E2E results table. Use measured output from the verification run.

## 10. Multi-tenant SaaS onboarding

- Workspaces isolate apps, tokens, settings, and incidents (`404` across tenant boundaries; SHA-256 hashed `ah_<id>_<secret>` tokens shown once).
- Three-step **Connect app** flow generates copy-paste outbound connectors for Kubernetes (managed-cluster), standalone Docker Compose, and Linux systemd VMs.
- Live telemetry checklist confirms heartbeat, Promtail logs, and Prometheus agent remote-write metrics within seconds.

Visual — Connect app 3-step wizard and live connector checklist.

## 11. Multi-environment healing & edge security model

- Unified `autoheal_target_*` metrics and a shared LangGraph pipeline remediate Kubernetes, Docker, and systemd targets through an environment capability matrix.
- The edge agent (`connector/agent/`) makes outbound-only calls, enforces a local target/action allowlist and memory caps, and executes only typed SDK/argv operations (`shell=False`).
- Recurrence escalation stops blind repeated limit bumps on leaking apps (`recurrence >= 2` within 1 hour escalates as a likely code defect).

Visual — SaaS architecture and capability matrix diagram.

## 12. Real-client verification results (external Payments & Inventory API)

- With Groq LLM enabled (`openai/gpt-oss-120b`), external `payments-api` (Docker) connected with live heartbeat, logs, and metrics:
  - **Crash (`docker kill`)**: detected in `30.1 s`, healed via `restart_service` (`agent:docker`) and verified in `24.72 s`.
  - **Memory leak (OOM #1)**: detected in `24.2 s`, raised `256 MiB → 512 MiB` via `increase_memory_limit` and verified in `24.01 s`.
  - **Memory leak recurrence (OOM #2)**: detected in `20.2 s` and escalated without raising limits again.
  - **Bad-currency 500 burst**: escalated via `escalate_to_dev` with Python stack-trace evidence and zero restarts.

Visual — Real-client E2E summary table and App detail view.

## 13. Roadmap & business value

- Migrate K8s log collection from Promtail to Grafana Alloy; ship in-cluster Helm connector chart for external customer K8s clusters.
- Upgrade logical label tenancy to hard multi-tenant enforcement via Loki `X-Scope-OrgID` (`auth_enabled: true`) and Grafana Mimir.
- Measure mean time to heal on common incidents while preserving consistent operator review, audit trails, and escalation records.

Visual — final incident timeline with detection, decision and recovery timestamps.

