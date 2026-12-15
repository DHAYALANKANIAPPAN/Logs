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
