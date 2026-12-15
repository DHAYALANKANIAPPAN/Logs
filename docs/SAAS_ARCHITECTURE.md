# Autoheal SaaS Architecture & Security Model

## Multi-Tenancy Model & Honest Limits

Autoheal v0.2 isolates workspaces (`tenants`) at the application, database, and telemetry-query layers:

- **Workspace & app scoping:** Every workspace gets a unique `tenant_id` and bearer `admin_token`. Every app gets a dedicated `ingest_token` scoped strictly to `(tenant_id, app_id)`. All `/api/v1/*` reads, approvals, token rotations, and deletions filter by `tenant_id` and return `404` across tenant boundaries. Kubernetes registrations additionally enforce global uniqueness on `(namespace, workload)` so no second tenant can claim an already-monitored cluster deployment.
- **Logical vs. hard telemetry isolation (honest limit):** In this prototype, Prometheus and Loki run in single-tenant mode (`auth_enabled: false`). Tenant isolation inside Prometheus and Loki is therefore **logical**—enforced via `tenant_id` and `app` labels combined with strict input validation (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$`) before building PromQL or LogQL queries.
- **Production isolation path:** In production, deploy Loki with `auth_enabled: true` and inject `X-Scope-OrgID: <tenant_id>` at `/ingest/v1/loki/push` and query time, and replace single-tenant Prometheus with Grafana Mimir enforcing per-tenant `X-Scope-OrgID` at `/ingest/v1/prom/write` and PromQL queries.

## Connector & Ingest Architecture

```
Customer Environment (Docker / Linux VM)           Autoheal SaaS Control Plane
┌────────────────────────────────────────┐         ┌─────────────────────────────────────┐
│ Customer App (unmodified)              │         │ Ingest Gateway                      │
│   stdout / journald / /metrics         │         │   POST /ingest/v1/loki/push         │
│                                        │ push    │   POST /ingest/v1/prom/write        │
│ Autoheal Connector                     │ ──────► │     (ingest_token -> Loki / Prom)   │
│   - promtail (logs -> Loki gateway)    │         │                                     │
│   - prom-agent (metrics -> remote_write)         │ Env-Scoped Observer + LangGraph     │
│   - autoheal-agent                     │ poll    │   Diagnose -> Guardrails -> Judge   │
│       :9877 /metrics (autoheal_target_*) ◄────── │   Pre-hooks -> Action Queue -> Verify│
│       typed local executor             │ result  │   POST /agent/v1/actions/{id}/result│
└────────────────────────────────────────┘         └─────────────────────────────────────┘
```

- **Outbound-only edge model:** The SaaS never connects inward to customer hosts or Docker daemons. The connector initiates all HTTP/HTTPS requests outbound (`heartbeat` every 15s, `actions/next` long-poll up to 20s, log push, and metric remote-write).
- **Managed-cluster Kubernetes mode:** Workloads inside the SaaS cluster are registered by `(namespace, workload)` and observed via existing Promtail, Prometheus, and `kube-state-metrics`, and remediated via `K8sProvider` (`kubectl` with `shell=False`).

  Tenant app IDs scope stored incidents, approval, and remediation budgets. Kubernetes telemetry correlation and typed mutations use the validated namespace and Deployment from the registration. Kubernetes telemetry in the shared backends is still isolated logically through the control plane and the exclusive registration.

## Capability Matrix

| `action_type` | `kubernetes` | `docker` | `vm` |
| --- | --- | --- | --- |
| `restart_service` | `kubectl rollout restart` | `docker restart` | `systemctl restart` |
| `scale_up` | `kubectl scale` (+1, capped) | Unsupported (escalates) | Unsupported (escalates) |
| `rollback` | `kubectl rollout undo` | Unsupported (escalates) | Unsupported (escalates) |
| `increase_memory_limit` | `kubectl set resources` | `docker update` (+ `start` if stopped) | `systemctl set-property MemoryMax` + `restart` |
| `escalate_to_dev` | Yes | Yes | Yes |

If an LLM proposes an action outside the target environment's capability list, deterministic guardrails convert it to `escalate_to_dev` and record the reason.

## Threat Model & Mitigations

1. **`/var/run/docker.sock` risk:** Mounting the Docker socket grants root-equivalent host privileges.
   - **Prototype mitigation:** `autoheal-agent` enforces a local target and operation allowlist (`AUTOHEAL_TARGET_CONTAINER`, `AUTOHEAL_ALLOWED_ACTIONS`, `AUTOHEAL_MAX_MEMORY`), validates all identifiers with `^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$`, rejects expired or mismatched actions, and never invokes `shell=True`.
   - **Production recommendation:** Run a read/filter Docker socket proxy (e.g., `tecnativa/docker-socket-proxy`) permitting only container inspect, stats, restart, start, and memory update on labeled containers.
2. **Label spoofing at the ingest gateway:** A compromised `ingest_token` could attempt to submit metrics/logs with forged `tenant_id`/`app` labels.
   - **Prototype mitigation:** Every token is scoped to one app and validated before forwarding; production should parse and overwrite/reject mismatched labels inside `/ingest/v1/*` before forwarding upstream (or enforce per-tenant `X-Scope-OrgID`).
3. **Token hygiene:** Admin and ingest tokens follow `ah_<8-hex>_<secret>`, are displayed once at creation or rotation, stored only as SHA-256 hashes + short prefixes, verified with `hmac.compare_digest`, and never logged.
4. **Prompt injection & untrusted logs:** All correlated logs are redacted for secrets/PII, escaped, and delimited inside `<untrusted_logs>` tags; deterministic guardrails override any AI proposal that violates caps or playbooks.

## Roadmap

- In-cluster Kubernetes connector Helm chart for external customer clusters.
- Native multi-tenant Loki (`auth_enabled: true`) and Grafana Mimir (`X-Scope-OrgID`) enforcement plus gateway label rewriting.
- OIDC/SSO, workspace RBAC, and multi-token workspace key rotation.
- Usage metering, billing integration, and additional runtime adapters (ECS, Nomad, Cloud Run).
