# Autoheal Agent Guide (`AGENTS.md`)

## Project Layout
- `backend/app/`: FastAPI SaaS API, SQLite store, tenant auth, telemetry observer, deterministic guardrails, onboarding generator, ingest gateway, and environment providers (`k8s`, `remote`).
- `backend/config/`: Guardrails (`guardrails.yaml`), environment-scoped rules (`rules.yaml`), log patterns (`log_patterns.yaml`), and playbooks (`playbooks.yaml`).
- `agents/autoheal_agents/`: LangGraph remediation pipeline, Groq client with model failover, rule/policy fallbacks, PII/secret redactor, pre/post hooks, verifier, and typed executor.
- `connector/`: Edge connector agent (`connector/agent/`), Dockerfile, and Jinja onboarding templates (`connector/templates/`).
- `frontend/`: React 18 + Vite + TypeScript operator console.
- `external-client-sample/`: Standalone Payments & Inventory API outside the SaaS for realistic E2E verification.
- `infra/`: k3d/Helm/telemetry bootstrap scripts and values (`kps-values.yaml`, `loki-stack-values.yaml`).
- `scripts/`: Verification, OpenAPI export, developer fault injection (`scripts/dev/`), and `run_real_client_test.sh`.
- `docs/`: Architecture, SaaS architecture, API contract, OpenAPI spec, decisions, demo script, and deck outline.

## Running Components
- **Infra & port-forwards**: `make infra` (or `make forward` to restore port-forwards on `3000`, `3100`, `8001`, `9090`).
- **Backend API**: `make backend` (listens on `0.0.0.0:8000` for local container ingest; `PYTHONPATH` includes `.` and `agents`).
- **Frontend**: `make frontend` (Vite dev server on `http://127.0.0.1:5173`; `VITE_USE_MOCK=true` for fixture mode).
- **Combined SaaS**: `make saas-up`.
- **Reset local DB**: `make reset-db`.

## Running Tests & Gates
- **Python unit & integration tests**: `.venv/bin/pytest -q` (or `make test`).
- **Frontend build, lint, tests**: `npm --prefix frontend run build`, `npm --prefix frontend run lint`, `npm --prefix frontend test`.
- **OpenAPI & TS types sync**: `.venv/bin/python scripts/export_openapi.py && npm --prefix frontend run generate:types`.
- **Real client E2E**: `scripts/run_real_client_test.sh --env docker` (or `make real-test`).
- **Smoke gate**: `make smoke`.

## Non-Negotiables
1. **Never leave tests red at the end of a phase.** Every phase ends with passing tests and real command output.
2. **Tenant isolation**: Every record, query, token, and action is scoped by `tenant_id`. Cross-tenant reads/mutations return `404` (never `403`).
3. **No fake triggers in the product**: No `/simulate` or chaos routes, buttons, or UI code in the SaaS. Fault injection belongs strictly outside the product (`scripts/dev/`, `external-client-sample/`, test scripts).
4. **Typed operations & least privilege**: The LLM never executes commands. All mutations use `shell=False` argv lists or typed SDK calls. The edge connector executes only local allowlist targets/operations within caps and rejects anything else.
5. **Input safety**: Validate `tenant_id`, `app`, container, unit, and namespace identifiers against `^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$` before use in PromQL, LogQL, argv, or paths (reject invalid input with `422`).
6. **Secrets & tokens**: Redact logs/secrets before LLM prompts. Show tokens once; store only SHA-256 hash + short prefix; verify with `hmac.compare_digest`; never log tokens or API keys.
7. **Deterministic fallbacks**: The full healing pipeline must function without Groq via `rule_fallback` and `policy_fallback`.
8. **Honest documentation**: Document logical vs hard telemetry isolation limits accurately in `docs/SAAS_ARCHITECTURE.md`.
