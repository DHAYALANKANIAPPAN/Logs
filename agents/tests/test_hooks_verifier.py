from types import SimpleNamespace

import httpx

from autoheal_agents import hooks
from autoheal_agents.verifier import verify
from backend.app.config import Config
from backend.app.observer import Observer
from backend.app.providers.base import Inventory, Plan, Sample, Snapshot
from backend.app.schemas import App, Incident, Pods, Signal, now
from backend.app.store import Store


def incident():
    return Incident(app="test-app", namespace="sample", severity="HIGH",
                    signal=Signal(type="metric_threshold", rule_id="not_ready", matched="Unavailable"))


async def test_audit_failure_blocks_but_hooks_complete(tmp_path, monkeypatch):
    config = Config()
    config.data_dir = tmp_path
    store = Store(tmp_path / "test.db")
    item = incident()
    store.create(item)

    def append(_config, filename, _record):
        if filename == "audit.jsonl":
            raise OSError("disk unavailable")

    monkeypatch.setattr(hooks, "append_record", append)
    async with httpx.AsyncClient() as http:
        usable = await hooks.run_hooks(config, store, http, item, "pre_heal", Plan("restart_service"), Snapshot())
    assert usable is False
    assert [(hook.name, hook.status) for hook in item.hooks] == [
        ("audit_log", "failed"), ("snapshot_state", "done"), ("notify_webhook", "skipped"),
    ]
    store.close()


async def test_verification_fails_when_pods_remain_unready():
    item = incident()
    item.healed_at = now()
    app = App(id=item.target_key, name=item.app, namespace=item.namespace, pods=Pods(ready=1, total=2))

    async def snapshot(_item):
        return Snapshot(desired=2, available=1)

    async def discover():
        return Inventory(apps={app.id: app})

    async def logs(*args, **kwargs):
        return []

    async def still_fires(*args, **kwargs):
        return True

    observer = SimpleNamespace(provider=SimpleNamespace(snapshot=snapshot, discover=discover, logs=logs),
                               still_fires=still_fires)
    result = await verify(observer, item, Snapshot())
    assert result.status == "failed"
    assert {check.name for check in result.checks if not check.passed} == {"replicas_available", "original_rule"}


async def test_managed_verification_uses_registered_target_for_availability_and_rule():
    event = incident()
    event.app_id = "app-workspace-id"
    event.tenant_id = "tenant-example"
    event.target = {"namespace": "sample", "workload": "actual-deployment"}
    key = "sample/actual-deployment"
    app = App(id=key, name="actual-deployment", namespace="sample", pods=Pods(ready=1, total=1))
    inventory = Inventory(apps={key: app})
    signals = [Sample({"namespace": "sample", "deployment": "actual-deployment"}, 0)]

    async def snapshot(_event):
        return Snapshot(desired=1, available=1)

    async def discover():
        return inventory

    async def prometheus(_query):
        return signals

    async def logs(*_args, **_kwargs):
        return []

    observer = Observer(Config(), SimpleNamespace(snapshot=snapshot, discover=discover,
                                                   prom=prometheus, logs=logs))
    first = await verify(observer, event, Snapshot())
    assert {check.name for check in first.checks if not check.passed} == {"original_rule"}
    signals.clear()
    assert (await verify(observer, event, Snapshot())).status == "passed"
