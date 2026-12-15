# Refactor Plan: Autoheal MVP → Multi-Tenant SaaS

## What Exists (Baseline Verified)
- **Infra**: k3d K3s cluster (`autoheal-demo`) with Prometheus (`kube-prometheus-stack`), Loki + Promtail (`loki-stack`), Grafana, Podinfo (`demo/podinfo`), and loopback port-forwards (`3000`, `3100`, `8001`, `9090`).
- **Backend & Agents**: FastAPI (`backend/app/`), SQLite store (`store.py`), Prometheus/Loki observer (`observer.py`), deterministic guardrails (`guardrails.py`), Kubernetes provider (`providers/k8s.py`), LangGraph pipeline (`agents/autoheal_agents/graph.py`) with Groq diagnosis/judge + rule/policy fallbacks + verifier + hooks.
- **Frontend**: React 18 + Vite + TypeScript console (`frontend/src/`) with Overview, Incidents, Chaos lab, and Settings drawer.
- **Baseline**: `18 passed` in `.venv/bin/pytest -q`; `make smoke` all PASS (`Preflight`, `Infrastructure`, `Backend API`, `Bad release end-to-end`, `Frontend build`).

## What Changes
- **Auth & Multi-Tenancy (`backend/app/store.py`, `auth.py`, `main.py`)**: Add `tenants`, `apps`, `actions`, `schema_version` tables; tenant-scoped `incidents`; bearer token auth (`ah_<id>_<secret>`, SHA-256 hashed + prefix lookup + `hmac.compare_digest`); rate limits on tenant creation and failed auth; CORS restricted via env; all `/api/v1/*` routes (except `POST /api/v1/tenants`) require admin token and return 404 across tenants.
- **Onboarding & Ingest (`backend/app/onboarding/`, `connector/`, `infra/`)**: Add app registration (`kubernetes`, `docker`, `vm`) with strict identifier validation (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$`), Jinja-rendered onboarding bundles (`docker` Compose, `vm` systemd installer, `kubernetes` managed selector), `/ingest/v1/loki/push` and `/ingest/v1/prom/write` authenticated gateways, and Prometheus remote write receiver (`infra/helm/kps-values.yaml`).
- **Edge Connector (`connector/agent/`, `connector/templates/`)**: Lightweight Python agent with local config allowlist, `15s` heartbeat, `actions/next` long-poll, `/agent/v1/actions/{id}/result`, `/metrics` on `:9877`, and typed Docker / systemd operations (`shell=False`, argv/SDK only).
- **Multi-Environment Pipeline (`backend/app/`, `agents/autoheal_agents/`)**: Registered-app observer per tenant & `env_type`, env-scoped `rules.yaml`, capability matrix + `escalate_to_dev` conversion, `RemoteAgentRemediator` alongside `K8sProvider`, env-aware snapshot & verifier, 1h recurrence escalation (`>= 2` prior resolved heals), per-tenant settings.
- **Frontend (`frontend/src/`)**: Workspace creation/sign-in flow, Apps page + 3-step Connect app wizard + App detail (rotate token / remove), tenant-scoped Overview/Incidents/Settings with env chip, executor, recurrence badge, and updated mock mode + Vitest/Testing Library suite.
- **External Sample & E2E (`external-client-sample/`, `scripts/run_real_client_test.sh`)**: Standalone FastAPI + SQLite Payments & Inventory app with real memory-leak and bad-currency bugs, `loadgen.py`, Docker/K8s/systemd configs, and customer-only E2E script.

## What Is Deleted
- `backend/app/chaos.py`, `backend/config/chaos_scenarios.yaml`, `/api/v1/simulate*` routes, and `infra/k8s/chaos/` references from product code (fault injection moved out of the product into `scripts/dev/inject_k8s.sh`).
- Frontend Chaos lab page, route, nav item, `frontend/src/mock/scenarios.json`, and all `simulate` / `chaos` / `scenario` client traces.
- MVP chaos tests replaced by tenant isolation, input safety, onboarding, agent, capability, and real-client tests.

## Phase Order
1. **S0 Foundations**: `REFACTOR_PLAN.md`, `AGENTS.md`, delete chaos from backend/API, add tenants/auth/scoped store/schemas, update `docs/api-contract.md` + `docs/openapi.json`. Gate: pytest green (isolation + 404 on `/simulate`).
2. **S1 Onboarding & Ingest**: Helm remote write receiver, app registration, input validation, onboarding templates, ingest gateway, agent heartbeat/metrics. Gate: register Docker app, run connector manually, verify `connected` + labeled Loki/Prom data.
3. **S2 Multi-Env Pipeline**: Env-aware observer & `rules.yaml`, `RemoteAgentRemediator`, `connector/agent/` Docker & VM operations, capability matrix, recurrence escalation, env-aware verifier. Gate: unit + fake-agent integration tests green; manual Docker crash heals.
4. **S3 External Client & Real Test**: `external-client-sample/` + `scripts/run_real_client_test.sh` (Docker + K8s). Gate: `--env docker` PASS with LLM on, `--llm off`, and `--break-key`.
5. **S4 Frontend**: Workspace onboarding, Apps & 3-step Connect app flow, App detail, updated Incidents/Overview/Settings, mock fixtures, Vitest tests. Gate: build, lint, tests green + live API check.
6. **S5 VM, Docs & Polish**: VM installer & `--env vm` check/skip, `SAAS_ARCHITECTURE.md`, `DEMO_SCRIPT.md`, `DECK_OUTLINE.md`, `DECISIONS.md`, `README.md`, updated `make smoke` + `make real-test`. Gate: all checks PASS.
