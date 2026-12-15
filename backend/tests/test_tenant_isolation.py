import sqlite3
import httpx

from backend.app.config import Config
from backend.app.main import create_app
from backend.app.schemas import Incident, Signal


async def _create_tenant(client: httpx.AsyncClient, name: str) -> tuple[str, dict[str, str]]:
    resp = await client.post("/api/v1/tenants", json={"name": name})
    assert resp.status_code == 201
    body = resp.json()
    return body["tenant"]["id"], {"Authorization": f"Bearer {body['admin_token']}"}


async def test_tenant_isolation_and_token_secrecy(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOHEAL_DATA_DIR", str(tmp_path))
    config = Config()
    config.data_dir = tmp_path
    app = create_app(config)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            t1_id, h1 = await _create_tenant(client, "tenant-alpha")
            t2_id, h2 = await _create_tenant(client, "tenant-beta")

            reg = await client.post(
                "/api/v1/apps",
                headers=h1,
                json={"name": "payments-api", "env_type": "docker", "target": {"container_name": "payments-api"}},
            )
            assert reg.status_code == 201
            reg_body = reg.json()
            app1_id = reg_body["app"]["id"]
            assert reg_body["onboarding"]["token_shown_once"] is True

            # Token must never be returned in subsequent GET calls or stored plaintext in SQLite
            list_a = await client.get("/api/v1/apps", headers=h1)
            assert list_a.status_code == 200
            assert len(list_a.json()) == 1
            assert "ah_" not in list_a.text

            conn = sqlite3.connect(tmp_path / "autoheal.db")
            rows = conn.execute("SELECT admin_token_hash FROM tenants").fetchall()
            app_rows = conn.execute("SELECT ingest_token_hash FROM apps").fetchall()
            conn.close()
            assert all(len(r[0]) == 64 for r in rows + app_rows)

            # Tenant B cannot list, fetch, rotate, or delete Tenant A's app (404)
            assert (await client.get("/api/v1/apps", headers=h2)).json() == []
            assert (await client.get(f"/api/v1/apps/{app1_id}", headers=h2)).status_code == 404
            assert (await client.post(f"/api/v1/apps/{app1_id}/rotate-token", headers=h2)).status_code == 404
            assert (await client.delete(f"/api/v1/apps/{app1_id}", headers=h2)).status_code == 404

            # Inject an awaiting_approval incident for Tenant A directly in store
            inc = Incident(
                tenant_id=t1_id,
                app_id=app1_id,
                env_type="docker",
                target={"container_name": "payments-api"},
                executor="agent:docker",
                app="payments-api",
                severity="CRITICAL",
                status="awaiting_approval",
                signal=Signal(type="metric_threshold", rule_id="target_down", matched="down"),
            )
            app.state.runtime.store.create(inc)

            assert (await client.get("/api/v1/incidents", headers=h2)).json() == []
            assert (await client.get(f"/api/v1/incidents/{inc.id}", headers=h2)).status_code == 404
            assert (await client.post(f"/api/v1/incidents/{inc.id}/approve", headers=h2)).status_code == 404
            assert (await client.get(f"/api/v1/incidents/{inc.id}", headers=h1)).status_code == 200

            # Tenant B's app ingest token cannot be used on Tenant A's action
            reg2 = await client.post(
                "/api/v1/apps",
                headers=h2,
                json={"name": "orders-api", "env_type": "docker", "target": {"container_name": "orders-api"}},
            )
            assert reg2.status_code == 201
            app2_id = reg2.json()["app"]["id"]
            import yaml
            compose_doc = yaml.safe_load(reg2.json()["onboarding"]["files"][0]["content"])
            token2 = compose_doc["services"]["autoheal-agent"]["environment"]["AUTOHEAL_TOKEN"]

            act1 = app.state.runtime.store.create_action(t1_id, app1_id, inc.id, "restart_service", {})
            poll2 = await client.get("/agent/v1/actions/next?wait=0", headers={"Authorization": f"Bearer {token2}"})
            assert poll2.status_code == 200 and poll2.json() == []
            res2 = await client.post(
                f"/agent/v1/actions/{act1}/result",
                headers={"Authorization": f"Bearer {token2}"},
                json={"status": "ok", "detail": "done"},
            )
            assert res2.status_code == 404

            # Bad token rejected with 401
            bad_ingest = await client.post("/ingest/v1/loki/push", headers={"Authorization": "Bearer ah_deadbeef_wrong"})
            assert bad_ingest.status_code == 401

            # K8s duplicate across tenants & denylist rejected
            async def fake_kubectl(*_args, **_kwargs):
                return "deployment.apps/sample"

            from backend.app import runtime as rt_mod
            old_kubectl = rt_mod.kubectl
            rt_mod.kubectl = fake_kubectl
            try:
                deny_ns = await client.post(
                    "/api/v1/apps",
                    headers=h1,
                    json={"name": "sys", "env_type": "kubernetes", "target": {"namespace": "kube-system", "workload": "coredns"}},
                )
                assert deny_ns.status_code == 409

                k1 = await client.post(
                    "/api/v1/apps",
                    headers=h1,
                    json={"name": "k-one", "env_type": "kubernetes", "target": {"namespace": "demo", "workload": "podinfo"}},
                )
                assert k1.status_code == 201

                k2 = await client.post(
                    "/api/v1/apps",
                    headers=h2,
                    json={"name": "k-two", "env_type": "kubernetes", "target": {"namespace": "demo", "workload": "podinfo"}},
                )
                assert k2.status_code == 409
            finally:
                rt_mod.kubectl = old_kubectl

            # Live /logs respects tenant boundary (404 cross-tenant) and redacts secrets
            assert (await client.get(f"/api/v1/logs?app_id={app1_id}", headers=h2)).status_code == 404
            from backend.app.providers.base import LogLine

            async def fake_logs(_selector, _start, limit=80):
                return [LogLine("demo", "podinfo-1", "app", 1000.0, "AMQ5000I message with token=secret123")]

            old_logs = app.state.runtime.observer.provider.logs
            app.state.runtime.observer.provider.logs = fake_logs
            try:
                logs_resp = await client.get(f"/api/v1/logs?app_id={app1_id}", headers=h1)
                assert logs_resp.status_code == 200
                entries = logs_resp.json()
                assert len(entries) == 1
                assert "secret123" not in entries[0]["line"]
                assert "AMQ5000I" in entries[0]["line"]
            finally:
                app.state.runtime.observer.provider.logs = old_logs

            # Tenant A delete cascades
            assert (await client.delete("/api/v1/tenant", headers=h1)).status_code == 200
            assert (await client.get("/api/v1/apps", headers=h1)).status_code == 401
