from backend.app.auth import generate_token
from backend.app.schemas import AppRegister, Incident, Settings, Signal
from backend.app.store import Store


def test_store_tenant_scoping_and_cascade_delete(tmp_path):
    store = Store(tmp_path / "incidents.db")
    _, h1, p1 = generate_token()
    _, h2, p2 = generate_token()
    t1 = store.create_tenant("acme", h1, p1, Settings())
    t2 = store.create_tenant("beta", h2, p2, Settings())

    _, ah1, ap1 = generate_token()
    app1 = store.create_app(
        t1.id,
        AppRegister(name="payments", env_type="docker", target={"container_name": "payments"}),
        ah1,
        ap1,
    )
    inc = Incident(
        tenant_id=t1.id,
        app_id=app1.id,
        env_type="docker",
        target=app1.target,
        executor="agent:docker",
        app=app1.name,
        severity="CRITICAL",
        status="detected",
        signal=Signal(type="metric_threshold", rule_id="target_down", matched="down"),
    )
    assert store.create(inc)
    assert store.seen(t1.id) == {(app1.id, "target_down")}
    assert store.seen(t2.id) == set()
    assert store.get(inc.id, tenant_id=t2.id) is None
    assert store.list(t2.id) == []

    store.finish(inc, "resolved", "healed", "ok")
    assert store.recurrence_count(t1.id, app1.id, "target_down") == 1

    store.release_cleared(t1.id, set(), {"target_down"})
    assert store.seen(t1.id) == set()

    store.delete_tenant(t1.id)
    assert store.get_tenant(t1.id) is None
    assert store.list_apps(t1.id) == []
    assert store.list(t1.id) == []
    store.close()


def test_store_release_cleared_scoped_to_single_app(tmp_path):
    store = Store(tmp_path / "incidents.db")
    _, h1, p1 = generate_token()
    tenant = store.create_tenant("acme", h1, p1, Settings())
    _, ah1, ap1 = generate_token()
    _, ah2, ap2 = generate_token()
    app1 = store.create_app(
        tenant.id,
        AppRegister(name="nova-store", env_type="vm", target={"unit": "nova-store.service"}),
        ah1,
        ap1,
    )
    app2 = store.create_app(
        tenant.id,
        AppRegister(name="payments-api", env_type="docker", target={"container_name": "payments-api"}),
        ah2,
        ap2,
    )
    inc1 = Incident(
        tenant_id=tenant.id,
        app_id=app1.id,
        env_type="vm",
        target=app1.target,
        executor="agent:systemd",
        app=app1.name,
        severity="WARNING",
        status="detected",
        signal=Signal(type="metric_threshold", rule_id="connector_offline", matched="stale"),
    )
    inc2 = Incident(
        tenant_id=tenant.id,
        app_id=app2.id,
        env_type="docker",
        target=app2.target,
        executor="agent:docker",
        app=app2.name,
        severity="WARNING",
        status="detected",
        signal=Signal(type="metric_threshold", rule_id="connector_offline", matched="stale"),
    )
    assert store.create(inc1)
    assert store.create(inc2)

    store.release_cleared(tenant.id, set(), {"connector_offline"}, app_id=app1.id)
    assert store.seen(tenant.id) == {(app2.id, "connector_offline")}
    assert not store.create(inc2)
    store.close()


def test_store_reset_app_budget_clears_recurrence_and_attempts(tmp_path):
    store = Store(tmp_path / "incidents.db")
    _, h1, p1 = generate_token()
    _, h2, p2 = generate_token()
    t1 = store.create_tenant("acme", h1, p1, Settings())
    t2 = store.create_tenant("beta", h2, p2, Settings())
    _, ah1, ap1 = generate_token()
    app = store.create_app(
        t1.id,
        AppRegister(name="pharma-catalog", env_type="kubernetes", target={"namespace": "pharma-demo", "workload": "pharma-catalog"}),
        ah1,
        ap1,
    )
    inc = Incident(
        tenant_id=t1.id,
        app_id=app.id,
        env_type="kubernetes",
        target=app.target,
        executor="k8s",
        app=app.name,
        namespace="pharma-demo",
        kind="Deployment",
        workload_id="pharma-demo/pharma-catalog",
        severity="CRITICAL",
        status="detected",
        signal=Signal(type="metric_threshold", rule_id="oom_killed", matched="oom"),
    )
    assert store.create(inc)
    store.reserve(inc)
    store.finish(inc, "resolved", "healed", "ok")

    assert store.recurrence_count(t1.id, app.id, "oom_killed") == 1
    assert len(store.recent_attempts(t1.id, app.id)) == 1
    assert not store.reset_app_budget(t2.id, app.id)

    assert store.reset_app_budget(t1.id, app.id)
    assert store.recurrence_count(t1.id, app.id, "oom_killed") == 0
    assert store.recent_attempts(t1.id, app.id) == []
    assert store.seen(t1.id) == set()
    assert len(store.list(t1.id)) == 1
    store.close()
