# Architecture

The operator runs the console and API on loopback. Kubernetes supplies workload state. Promtail and Prometheus collect telemetry without changes to the customer workload.

```mermaid
flowchart LR
  Apps[Kubernetes workloads] -->|stdout| Promtail
  Promtail --> Loki
  Apps -->|application metrics| Prometheus
  KSM[kube-state-metrics] --> Prometheus
  Kubelet[cAdvisor] --> Prometheus
  Prometheus --> API[FastAPI observer]
  Loki --> API
  API <--> Store[(SQLite incident state)]
  Console[React console] <-->|API polls and operator actions| API
  API --> Graph[Remediation pipeline]
  Graph -->|bounded evidence| Groq
  Graph -->|typed actions| KubeAPI[Kubernetes API]
  Graph -->|hook events| Audit[(Audit JSONL)]
```

## Remediation pipeline

```mermaid
flowchart TD
  Observe[Correlate signal and evidence] --> Diagnose
  Diagnose --> Guard[Deterministic guardrails]
  Guard --> Judge[Judge and policy gate]
  Judge -->|Rejected or escalation requested| Escalate[Post-heal escalation hooks]
  Judge -->|Eligible| Approval{Operator approval required?}
  Approval -->|Yes| Await[Await approval]
  Approval -->|No| Pre[Pre-heal hooks]
  Await -->|Approved| Pre
  Pre -->|Audit unavailable| Escalate
  Pre --> Execute
  Execute --> Wait[Wait for fresh telemetry]
  Wait --> Verify
  Verify -->|Verified| Post[Post-heal hooks]
  Verify -->|Eligible to retry| Diagnose
  Verify -->|Attempts exhausted| Escalate
  Post --> Resolved
  Escalate --> Escalated
```

## Incident lifecycle

```mermaid
stateDiagram-v2
  [*] --> Detected
  Detected --> Diagnosing
  Detected --> Resolved: signal self-recovered
  Diagnosing --> Judging
  Judging --> AwaitingApproval
  Judging --> Healing
  Judging --> Escalated
  AwaitingApproval --> Healing
  AwaitingApproval --> Resolved: signal self-recovered
  Healing --> Verifying
  Healing --> Escalated: execution or policy failure
  Verifying --> Resolved: all checks passed
  Verifying --> Diagnosing: retry allowed
  Verifying --> Escalated: checks failed
```

## Implementation scope

- Kubernetes discovery covers Deployments, StatefulSets and DaemonSets. The typed mutator handles Deployments. The console marks the other workload kinds and any exposed protected namespaces as read-only.
- Prometheus and Loki supply read-only telemetry. The Kubernetes API supplies a fresh workload snapshot and handles the typed changes. The observer correlates recent logs and uses rollout history to distinguish a failed release from an older fault.
- The LangGraph workflow supports two concurrent incidents. It uses SQLite for incident history, the open-incident key, signal latches and mutation budgets. The audit and pre-change snapshot are append-only JSONL files.
- The deterministic playbooks authorize the mutations. An AI proposal or Judge can escalate or narrow an allowed change. A missing credential, rejected credential or failed model request uses rule diagnosis and policy review.
- The demo runs a single API process with a dedicated kubeconfig. Docker and VM provider adapters, multi-cluster management, governed handling of unknown failure classes and a Grafana Alloy migration belong on the roadmap.
