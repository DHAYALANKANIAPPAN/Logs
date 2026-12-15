# Autoheal SaaS

Autoheal is a multi-tenant observability and self-healing platform supporting **Kubernetes** (managed-cluster mode), **standalone Docker containers**, and **Linux systemd services (VM)**. Workspaces onboard apps through a copy-paste outbound connector (`promtail`, `prom-agent`, and `autoheal-agent`) and observe incidents through detection, Groq AI diagnosis (with deterministic rule fallback), LLM-as-a-Judge safety review, pre/post audit hooks, typed remediation, and post-heal verification.

## Quickstart

On Linux or WSL2, install Docker, GNU Make, Python 3.11+, Node 18+, npm, curl, and jq.

```sh
make setup
make infra          # starts local k3d cluster, Prometheus (remote-write), Loki, Grafana, and port-forwards
make verify-infra   # verifies monitoring and telemetry endpoints
make backend        # starts FastAPI SaaS API on 0.0.0.0:8000
make frontend       # starts React console on http://127.0.0.1:5173
```

1. Open `http://127.0.0.1:5173` and create a workspace (save the one-time admin token).
2. Go to **Apps → Connect app**, choose **Kubernetes**, **Docker container**, or **Linux server**, and run the generated connector command on the target host.
3. For Groq AI diagnosis/judge, copy `.env.example` to `.env` and set `GROQ_API_KEY`. Rule and policy fallbacks run automatically when Groq is disabled, unconfigured, or unreachable.

## Verification & Real-Client E2E

The [standalone Pharma Catalog](external-pharma/README.md) uses a real Kaggle dataset and provides a Kubernetes export-load recovery exercise. If port 3000 is occupied, set `AUTOHEAL_GRAFANA_PORT` to a free local port for both telemetry forwarding and the infrastructure or smoke gate.

```sh
make test           # Python unit & integration tests (tenant isolation, input safety, onboarding, agent, multi-env)
npm --prefix frontend run build && npm --prefix frontend run lint && npm --prefix frontend test
make real-test      # runs scripts/run_real_client_test.sh --env docker against external-client-sample/
make smoke          # full preflight, infra, unit tests, frontend gates, and crash E2E check
```

Additional real-client modes:
- `bash scripts/run_real_client_test.sh --env docker --llm off`
- `bash scripts/run_real_client_test.sh --env docker --llm on --break-key`
- `bash scripts/run_real_client_test.sh --env k8s`
- `bash scripts/run_real_client_test.sh --env vm`

## Documentation

- [SaaS Architecture & Security Model](docs/SAAS_ARCHITECTURE.md)
- [MVP Architecture](docs/ARCHITECTURE.md)
- [API Contract](docs/api-contract.md) and [OpenAPI Specification](docs/openapi.json)
- [SaaS Demo Script](docs/DEMO_SCRIPT.md)
- [Deck Outline](docs/DECK_OUTLINE.md)
- [Implementation Decisions](docs/DECISIONS.md)
- [Refactor Plan](docs/REFACTOR_PLAN.md)
