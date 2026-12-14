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

## 10. Roadmap

- Add Docker discovery and remediation, then define a VM provider.
- Migrate demo log collection from Promtail to Grafana Alloy.
- Validate broader remediation and multi-cluster policy independently.

Visual — provider interfaces and rollout stages.

## 11. Business value

- Measure time saved on common, repeatable incidents.
- Give operators a consistent review and escalation record.
- Evaluate adoption with a small allowlist of approved workloads and rules.

Visual — final incident timeline with detection, decision and recovery timestamps.
