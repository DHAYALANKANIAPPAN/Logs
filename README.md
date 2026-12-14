# Autoheal

Autoheal discovers Kubernetes workloads from telemetry and follows incidents through detection, diagnosis, policy review, remediation and verification. The React console shows the evidence, Judge decision, hooks, actions and health checks for each incident. The demo runs against unmodified Podinfo in a dedicated K3s cluster.

## Start the demo

On Linux or WSL2, install Docker, GNU Make, Python 3.11 or later with `venv`, Node 18 or later, npm, curl and jq. The full demo's pinned stress image targets linux/amd64. `make setup` installs the Kubernetes CLI tools and application dependencies locally. The first infrastructure run downloads the telemetry images.

Run the first three commands in one terminal. Keep the backend and frontend running in separate terminals and run the last command in a third.

```sh
make setup
make infra
make verify-infra
make backend
make frontend
make e2e
```

Open the dashboard at `http://127.0.0.1:5173` and the API documentation at `http://127.0.0.1:8000/docs`.

The default `make e2e` runs the three core scenarios with the LLM disabled. For Groq, copy `.env.example` to `.env`, set `GROQ_API_KEY` and start the backend. Run `LLM_ENABLED=true make e2e` to exercise enabled mode. Set `REQUIRE_AI=true` to require an actual Groq response for diagnosis and review. The rule and policy fallbacks work with a missing or rejected credential.

Use `make reset-demo` to restore the workload between demonstrations. Incident history and audit data are stored in the ignored `data/` directory. The dashboard's top bar shows telemetry reachability. Use `make forward` to restore forwarding if a terminal session stops.

## Verify the prototype

```sh
make smoke
.venv/bin/pytest -q
.venv/bin/python scripts/04_llm_fallback_test.py
npm --prefix frontend run lint
```

Use `VITE_USE_MOCK=true make frontend` for the console with fixture data. The deployed demo uses ports 3000, 3100, 8000, 8001, 9090 and 5173 on loopback.

The installer defaults to a dedicated local k3d cluster and stores its kubeconfig under `.local/`. Set `KUBECONFIG` to use an existing dedicated K3s demo cluster. Run `bash infra/scripts/teardown.sh` to stop port forwarding, or pass `--delete-local-cluster` to also delete the k3d demo cluster.

## Documentation

- [Architecture and implementation scope](docs/ARCHITECTURE.md)
- [API contract](docs/api-contract.md)
- [Demo script](docs/DEMO_SCRIPT.md)
- [Deck outline](docs/DECK_OUTLINE.md)
- [Implementation decisions](docs/DECISIONS.md)
