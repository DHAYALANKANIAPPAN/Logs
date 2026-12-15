from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.config import AgentConfig, parse_memory_bytes, validate_id
from agent.metrics import MetricsCollector
from agent.operations import ActionExecutor


def _cfg(env_type: str = "docker", target: str = "payments-api") -> AgentConfig:
    return AgentConfig(
        saas_url="http://127.0.0.1:8000",
        token="ah_12345678_secret",
        env_type=env_type,
        target=target,
        app_name="payments-api",
        allowed_actions=frozenset({"restart_service", "increase_memory_limit"}),
        max_memory_bytes=parse_memory_bytes("1Gi"),
    )


def test_agent_source_never_uses_shell_true():
    agent_dir = Path(__file__).resolve().parents[1] / "agent"
    for path in agent_dir.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "shell=True" not in text, f"shell=True found in {path}"


def test_agent_rejects_disallowed_action_target_cap_and_expiry():
    executor = ActionExecutor(_cfg())

    # Wrong target
    res = executor.execute({
        "action_type": "restart_service",
        "env_type": "docker",
        "target": {"container_name": "other-container"},
        "params": {},
        "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
    })
    assert res["status"] == "rejected"

    # Disallowed action
    res = executor.execute({
        "action_type": "scale_up",
        "env_type": "docker",
        "target": {"container_name": "payments-api"},
        "params": {"replicas": 3},
        "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
    })
    assert res["status"] == "rejected"

    # Exceeds cap
    res = executor.execute({
        "action_type": "increase_memory_limit",
        "env_type": "docker",
        "target": {"container_name": "payments-api"},
        "params": {"memory_limit": "2Gi"},
        "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
    })
    assert res["status"] == "rejected"

    # Expired
    res = executor.execute({
        "action_type": "restart_service",
        "env_type": "docker",
        "target": {"container_name": "payments-api"},
        "params": {},
        "expires_at": (datetime.now(UTC) - timedelta(seconds=5)).isoformat(),
    })
    assert res["status"] == "rejected"


def test_agent_validates_unsafe_identifiers():
    with pytest.raises(ValueError):
        validate_id("../bad")
    with pytest.raises(ValueError):
        validate_id("bad;rm -rf /")


def test_agent_executes_docker_restart_and_memory_update_with_fake_client():
    calls = []

    class FakeContainer:
        def __init__(self):
            self.status = "exited"
            self.attrs = {
                "State": {"Running": False, "OOMKilled": True, "ExitCode": 137, "StartedAt": "2026-12-15T00:00:00Z"},
                "HostConfig": {"Memory": 256 * 1024**2},
                "RestartCount": 0,
            }

        def reload(self):
            pass

        def restart(self, timeout=15):
            calls.append(("restart", timeout))
            self.status = "running"
            self.attrs["State"]["Running"] = True

        def update(self, **kwargs):
            calls.append(("update", kwargs))
            self.attrs["HostConfig"]["Memory"] = kwargs["mem_limit"]

        def start(self):
            calls.append(("start",))
            self.status = "running"
            self.attrs["State"]["Running"] = True
            self.attrs["State"]["OOMKilled"] = False

        def stats(self, stream=False):
            return {"memory_stats": {"usage": 100 * 1024**2, "limit": self.attrs["HostConfig"]["Memory"]}, "cpu_stats": {}, "precpu_stats": {}}

    fake_container = FakeContainer()
    fake_docker = SimpleNamespace(containers=SimpleNamespace(get=lambda name: fake_container))

    collector = MetricsCollector(_cfg(), docker_client=fake_docker)
    state = collector.refresh()
    assert state.up is False and state.oom_killed is True and state.exit_code == 137

    executor = ActionExecutor(_cfg(), docker_client=fake_docker)
    res = executor.execute({
        "action_type": "increase_memory_limit",
        "env_type": "docker",
        "target": {"container_name": "payments-api"},
        "params": {"memory_limit": "512Mi"},
        "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
    })
    assert res["status"] == "ok"
    assert calls[0] == ("update", {"mem_limit": 512 * 1024**2, "memswap_limit": 512 * 1024**2})
    assert calls[1] == ("start",)
    assert collector.refresh().up is True


def test_agent_executes_vm_systemctl_without_shell(monkeypatch):
    from agent import operations

    invoked = []

    def fake_run(argv, **kwargs):
        invoked.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="ActiveState=active\nMemoryMax=536870912\nNRestarts=1\n")

    monkeypatch.setattr(operations.subprocess, "run", fake_run)
    executor = ActionExecutor(_cfg(env_type="vm", target="payments-api.service"))
    res = executor.execute({
        "action_type": "increase_memory_limit",
        "env_type": "vm",
        "target": {"unit": "payments-api.service"},
        "params": {"memory_limit": "512Mi"},
        "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
    })
    assert res["status"] == "ok"
    assert all(opts["shell"] is False for _, opts in invoked)
    assert ["systemctl", "set-property", "--runtime", "payments-api.service", f"MemoryMax={512 * 1024**2}"] in [a for a, _ in invoked]
    assert ["systemctl", "restart", "payments-api.service"] in [a for a, _ in invoked]


def test_agent_collects_vm_cpu_ratio_and_memory(monkeypatch):
    from agent import metrics

    samples = iter([
        "ActiveState=active\nNRestarts=0\nMemoryCurrent=104857600\nMemoryMax=536870912\nCPUUsageNSec=1000000000\nExecMainStatus=0\n",
        "ActiveState=active\nNRestarts=0\nMemoryCurrent=157286400\nMemoryMax=536870912\nCPUUsageNSec=2500000000\nExecMainStatus=0\n",
    ])
    times = iter([10.0, 15.0])

    monkeypatch.setattr(metrics.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout=next(samples)))
    monkeypatch.setattr(metrics.time, "monotonic", lambda: next(times))

    collector = MetricsCollector(_cfg(env_type="vm", target="nova-store.service"))
    first = collector.refresh()
    second = collector.refresh()

    assert first.memory_bytes == 104857600
    assert first.memory_limit_bytes == 536870912
    assert first.cpu_ratio == 0.0
    assert second.memory_bytes == 157286400
    assert pytest.approx(second.cpu_ratio, rel=1e-3) == 0.3
