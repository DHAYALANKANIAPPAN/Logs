from backend.app.config import Config
from backend.app.guardrails import validate
from backend.app.providers.base import Snapshot
from backend.app.schemas import ActionParams, Incident, Signal, now


def incident(rule, **fields):
    return Incident(app="test-app", namespace="sample", severity="CRITICAL",
                    signal=Signal(type="metric_threshold", rule_id=rule, matched="test"), **fields)


def test_reject_namespace_unknown_action_and_bad_name():
    config = Config()
    item = incident("not_ready")
    for action, namespace, app in (
        ("restart_service", "kube-system", "test-app"),
        ("delete_pods", "sample", "test-app"),
        ("restart_service", "sample", "a; rm -rf /"),
    ):
        item.namespace, item.app = namespace, app
        assert validate(config, item, Snapshot(), action, ActionParams(), []).plan is None


def test_checks_replica_limits_and_increment():
    config = Config()
    item = incident("high_cpu")
    assert validate(config, item, Snapshot(desired=4), "scale_up", ActionParams(), []).plan.replicas == 5
    assert not validate(config, item, Snapshot(desired=5), "scale_up", ActionParams(), []).plan
    assert not validate(config, item, Snapshot(desired=2), "scale_up", ActionParams(replicas=5), []).plan


def test_memory_limit_capped_and_unambiguous():
    config = Config()
    item = incident("oom_killed", container="work")
    state = Snapshot(containers={"work": {"resources": {"limits": {"memory": "768Mi"}}}})
    gate = validate(config, item, state, "increase_memory_limit", ActionParams(memory_limit="8Gi"), [])
    assert gate.plan.memory_limit == "1024Mi"
    state.containers["work"]["resources"]["limits"]["memory"] = "1Gi"
    assert not validate(config, item, state, "increase_memory_limit", ActionParams(), []).plan


def test_checks_cooldown_attempt_budget_and_trusted_rules():
    config = Config()
    item = incident("not_ready")
    history = [now().timestamp()]
    assert "cooldown" in validate(config, item, Snapshot(), "restart_service", ActionParams(), history).reason
    assert "hourly" in validate(config, item, Snapshot(), "restart_service", ActionParams(), history * 4).reason
    assert not validate(config, item, Snapshot(desired=2), "scale_up", ActionParams(), []).plan
    item.action_attempts = 2
    assert "attempt" in validate(config, item, Snapshot(), "restart_service", ActionParams(), []).reason
