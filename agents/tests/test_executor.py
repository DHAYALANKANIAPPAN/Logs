from types import SimpleNamespace

import pytest

from backend.app.providers import k8s
from backend.app.providers.base import Plan
from backend.app.schemas import Incident, Signal


def target(app="test-app"):
    return Incident(app=app, namespace="sandbox", severity="HIGH",
                    signal=Signal(type="metric_threshold", rule_id="not_ready", matched="Unavailable"))


async def test_dry_run_never_invokes_subprocess(monkeypatch):
    monkeypatch.setattr(k8s.subprocess, "run", lambda *a, **kw: pytest.fail("Dry run executed kubectl"))
    assert "Dry run" in await k8s.apply_plan(target(), Plan("restart_service"), dry_run=True)


async def test_invalid_name_never_reaches_subprocess(monkeypatch):
    monkeypatch.setattr(k8s.subprocess, "run", lambda *a, **kw: pytest.fail("Invalid name reached kubectl"))
    with pytest.raises(ValueError, match="Invalid workload"):
        await k8s.apply_plan(target("a; rm -rf /"), Plan("restart_service"))


async def test_uses_fixed_argv_and_shell_false(monkeypatch):
    calls = []

    def run(argv, **options):
        calls.append((argv, options))
        return SimpleNamespace(stdout="restart requested")

    async def inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(k8s.subprocess, "run", run)
    monkeypatch.setattr(k8s.asyncio, "to_thread", inline)
    registered = target("operator-alias")
    registered.target = {"namespace": "sandbox", "workload": "test-app", "kind": "Deployment"}
    assert await k8s.apply_plan(registered, Plan("restart_service")) == "restart requested"
    argv, options = calls[0]
    assert argv == ["kubectl", "--request-timeout=10s", "-n", "sandbox", "rollout", "restart", "deployment/test-app"]
    assert all(isinstance(call, list) and opts["shell"] is False for call, opts in calls)
    assert options["timeout"] > 0
