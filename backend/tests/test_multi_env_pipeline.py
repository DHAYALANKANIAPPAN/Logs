import asyncio
from types import SimpleNamespace

import httpx
import pytest
import yaml

from autoheal_agents.graph import Pipeline
from backend.app.config import Config
from backend.app.guardrails import validate
from backend.app.main import create_app
from backend.app.observer import Observer, render_query
from backend.app.providers.base import Plan, Snapshot
from backend.app.schemas import ActionParams, Incident, Settings, Signal


def test_render_query_rejects_injection_strings():
    with pytest.raises(ValueError):
        render_query('autoheal_target_up{tenant_id="{tenant_id}",app="{app}"}', 't1', 'x"} or vector(1) #')
    with pytest.raises(ValueError):
        render_query('autoheal_target_up{tenant_id="{tenant_id}",app="{app}"}', '../bad', 'app1')


def test_capability_matrix_converts_unsupported_action_to_escalation():
    config = Config()
    item = Incident(
        tenant_id="ten-1",
        app_id="app-1",
        env_type="docker",
        target={"container_name": "payments-api"},
        executor="agent:docker",
        supported_actions=["restart_service", "increase_memory_limit", "escalate_to_dev"],
        app="payments-api",
        severity="CRITICAL",
        signal=Signal(type="metric_threshold", rule_id="crash_loop", matched="restarts"),
    )
    gate = validate(config, item, Snapshot(desired=1, available=1), "scale_up", ActionParams(replicas=2), [])
    assert gate.plan == Plan("escalate_to_dev")
    assert "unsupported" in gate.reason


async def test_pipeline_recurrence_dry_run_and_approval(tmp_path):
    config = Config()
    config.data_dir = tmp_path
    config.policy.verify_delay_seconds = 15
    from backend.app.store import Store

    db = Store(tmp_path / "test.db")
    applied = []

    class FakeRemediator:
        async def snapshot(self, _incident):
            return Snapshot(desired=1, available=0, containers={"app": {"resources": {"limits": {"memory": "256Mi"}}}}, restarts={"app": 0})

        async def apply(self, _incident, plan, dry_run=False):
            applied.append((plan.action, dry_run))
            return "ok"

    observer = SimpleNamespace(
        provider=FakeRemediator(),
        evidence_for=lambda _inc: asyncio.sleep(0),
    )

    async with httpx.AsyncClient() as http:
        pipeline = Pipeline(config, db, observer, http, executors={"agent:docker": FakeRemediator()})

        # Dry run changes nothing
        inc_dry = Incident(
            tenant_id="ten-1", app_id="app-dry", env_type="docker", target={"container_name": "pay"},
            executor="agent:docker", app="pay", severity="CRITICAL",
            signal=Signal(type="metric_threshold", rule_id="target_down", matched="down"),
        )
        assert db.create(inc_dry)
        await pipeline.run(inc_dry, Settings(llm_enabled=False, dry_run=True))
        saved_dry = db.get(inc_dry.id)
        assert saved_dry.status == "escalated"
        assert applied == [("restart_service", True)]

        # Require approval pauses
        inc_app = Incident(
            tenant_id="ten-1", app_id="app-approval", env_type="docker", target={"container_name": "pay"},
            executor="agent:docker", app="pay", severity="CRITICAL",
            signal=Signal(type="metric_threshold", rule_id="target_down", matched="down"),
        )
        assert db.create(inc_app)
        await pipeline.run(inc_app, Settings(llm_enabled=False, require_approval=True))
        assert db.get(inc_app.id).status == "awaiting_approval"

        # Recurrence >= 2 skips auto-heal and escalates
        inc_rec = Incident(
            tenant_id="ten-1", app_id="app-rec", env_type="docker", target={"container_name": "pay"},
            executor="agent:docker", app="pay", severity="CRITICAL", recurrence=2,
            signal=Signal(type="metric_threshold", rule_id="oom_killed", matched="oom"),
        )
        assert db.create(inc_rec)
        await pipeline.run(inc_rec, Settings(llm_enabled=False))
        saved_rec = db.get(inc_rec.id)
        assert saved_rec.status == "escalated"
        assert "Recurring incident" in (saved_rec.outcome_reason or "")
        assert saved_rec.executed_action is None
    db.close()


async def test_fake_agent_protocol_roundtrip_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOHEAL_DATA_DIR", str(tmp_path))
    config = Config()
    config.data_dir = tmp_path
    config.agent_action_timeout = 1
    app = create_app(config)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            t_resp = await client.post("/api/v1/tenants", json={"name": "agent-test"})
            t_headers = {"Authorization": f"Bearer {t_resp.json()['admin_token']}"}
            reg = await client.post(
                "/api/v1/apps",
                headers=t_headers,
                json={"name": "payments-api", "env_type": "docker", "target": {"container_name": "payments-api"}},
            )
            assert reg.status_code == 201
            app_id = reg.json()["app"]["id"]
            compose = yaml.safe_load(reg.json()["onboarding"]["files"][0]["content"])
            token = compose["services"]["autoheal-agent"]["environment"]["AUTOHEAL_TOKEN"]
            a_headers = {"Authorization": f"Bearer {token}"}

            hb = await client.post(
                "/agent/v1/heartbeat",
                headers=a_headers,
                json={"version": "0.2.0", "host": "h1", "env_type": "docker", "targets": ["payments-api"], "capabilities": ["restart_service"]},
            )
            assert hb.status_code == 200
            app_view = (await client.get(f"/api/v1/apps/{app_id}", headers=t_headers)).json()
            assert app_view["status"] == "connected"
            assert app_view["connector"]["host"] == "h1"

            inc = Incident(
                tenant_id=t_resp.json()["tenant"]["id"],
                app_id=app_id,
                env_type="docker",
                target={"container_name": "payments-api"},
                executor="agent:docker",
                app="payments-api",
                severity="CRITICAL",
                signal=Signal(type="metric_threshold", rule_id="target_down", matched="down"),
            )
            rt = app.state.runtime
            rt.store.create(inc)

            # Successful action execution
            apply_task = asyncio.create_task(rt.remote_remediator.apply(inc, Plan("restart_service")))
            await asyncio.sleep(0.05)
            actions = (await client.get("/agent/v1/actions/next?wait=0", headers=a_headers)).json()
            assert len(actions) == 1
            act_id = actions[0]["id"]
            res = await client.post(
                f"/agent/v1/actions/{act_id}/result",
                headers=a_headers,
                json={"status": "ok", "detail": "restarted"},
            )
            assert res.status_code == 200
            assert await apply_task == "restarted"

            # Rejected action fails remediator
            apply_rej = asyncio.create_task(rt.remote_remediator.apply(inc, Plan("restart_service")))
            await asyncio.sleep(0.05)
            act2 = (await client.get("/agent/v1/actions/next?wait=0", headers=a_headers)).json()[0]
            await client.post(
                f"/agent/v1/actions/{act2['id']}/result",
                headers=a_headers,
                json={"status": "rejected", "detail": "not in local allowlist"},
            )
            with pytest.raises(RuntimeError, match="not in local allowlist"):
                await apply_rej

            # Remote timeout raises RuntimeError -> pipeline escalates
            with pytest.raises(RuntimeError, match="expired"):
                await rt.remote_remediator.apply(inc, Plan("restart_service"))
