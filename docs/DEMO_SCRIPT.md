# Five-Minute SaaS Demo Script

## Before the Demo

1. Ensure the cluster, telemetry port-forwards (`3000`, `3100`, `8001`, `9090`), and `autoheal/agent:dev` image are ready (`make infra`, `make forward`, `make backend`, `make frontend`).
2. Start the external sample app (`docker compose -f external-client-sample/docker-compose.yml up -d --build`) and verify `http://127.0.0.1:8080/health` returns `{"status":"ok"}`.
3. Open the console at `http://127.0.0.1:5173`.

## 0:00–0:45 · Create a Workspace & Connect an App

1. On the first-run screen, enter a workspace name (e.g. `acme-prod`) and click **Create workspace**.
2. Copy the one-time admin token and click **Continue to dashboard**.
3. Open **Apps** → **Connect app**:
   - Name: `payments-api`
   - Environment: **Docker container** (`container_name: payments-api`)
   - Check **App exposes Prometheus metrics** (`host.docker.internal:8080`, `/metrics`)
   - Click **Generate connector**, copy the generated Compose files (`autoheal-connector.yml`, `promtail-config.yml`, `prometheus-agent.yml`), and run `docker compose -f autoheal-connector.yml up -d`.
4. Watch Step 3 (**Waiting for telemetry**) tick off connector heartbeat, logs arriving, and metrics arriving until `payments-api is connected`.

## 0:45–2:15 · Crash Recovery (Docker)

1. Run baseline traffic (`python3 external-client-sample/loadgen.py --mode normal --duration 15`) and confirm `payments-api` is `healthy`.
2. Kill the container externally:
   ```sh
   docker kill payments-api
   ```
3. Open **Incidents** and watch the `target_down` incident flow through `detected` → `diagnosing` (Groq AI) → `judging` → `healing` (`agent:docker` executes `restart_service`) → `verifying` → `resolved`.
4. Verify `http://127.0.0.1:8080/health` returns HTTP 200.

## 2:15–3:45 · Memory Leak OOM Heal & Recurrence Escalation

1. Drive real report-export load until `payments-api` OOM-kills:
   ```sh
   python3 external-client-sample/loadgen.py --mode export-heavy --duration 120
   ```
2. Watch `oom_killed` resolve via `increase_memory_limit` (`256Mi` → `512Mi`) and confirm with `docker inspect payments-api`.
3. Run `export-heavy` a second time. Show that Autoheal detects the repeat within 1 hour, marks `recurrence: 2`, skips raising memory blindly, and escalates (`escalate_to_dev`) with `"Recurring incident, likely a code defect."`

## 3:45–4:45 · Application Error Spike Escalation

1. Run invalid currency traffic (`python3 external-client-sample/loadgen.py --mode bad-currency --duration 30 --rps 15`).
2. Open the `error_rate_high` incident, point out the captured Python `Traceback` in **Recent logs**, and show that Autoheal escalates without restarting the healthy process.

## 4:45–5:00 · Automated Real-Client Suite

For a single-command automated rehearsal of all scenarios (plus LLM-off and broken-key fallbacks), run:
```sh
make real-test
```
