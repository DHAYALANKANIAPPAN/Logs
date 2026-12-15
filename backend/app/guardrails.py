import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from autoheal_agents.fallback import playbook_action

from .config import Config
from .providers.base import Plan, Snapshot
from .providers.k8s import valid_name
from .schemas import CAPABILITIES, Action, ActionParams, Incident, now, validate_safe_id

QUANTITY = re.compile(r"([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))(Ki|Mi|Gi|Ti|Pi|Ei|[nmu]|[kKMGTPE]|[eE][+-]?[0-9]+)?")
SUFFIXES = {
    "n": Decimal("1e-9"), "u": Decimal("1e-6"), "m": Decimal("1e-3"),
    "k": 1000, "K": 1000, "M": 10**6, "G": 10**9, "T": 10**12, "P": 10**15, "E": 10**18,
    **{name: 1024**power for power, name in enumerate(("Ki", "Mi", "Gi", "Ti", "Pi", "Ei"), 1)},
}
MIB = 1024**2


def memory_bytes(value: str) -> int:
    match = QUANTITY.fullmatch(value)
    if not match:
        raise ValueError("Unsupported memory quantity")
    number, suffix = match.groups()
    try:
        if suffix and suffix.startswith(("e", "E")) and len(suffix) > 1:
            exponent = int(suffix[1:])
            if abs(exponent) > 30:
                raise ValueError("Unsafe memory exponent")
            return int(Decimal(number).scaleb(exponent))
        return int(Decimal(number) * SUFFIXES.get(suffix, 1))
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Unsupported memory quantity") from exc


@dataclass(frozen=True)
class Gate:
    plan: Plan | None
    reason: str = ""


def validate(config: Config, item: Incident, snapshot: Snapshot | None, action: Action,
             params: ActionParams, history: list[float]) -> Gate:
    policy = config.policy
    if action not in policy.allowed_actions:
        return Gate(None, "Action is outside the allowlist.")
    if action not in CAPABILITIES[item.env_type]:
        return Gate(
            Plan("escalate_to_dev"),
            f"Action {action} is unsupported for {item.env_type}; converted to escalate_to_dev.",
        )
    if action == "escalate_to_dev":
        return Gate(Plan(action))

    if item.env_type == "kubernetes":
        try:
            target = item.kubernetes_target()
        except ValueError:
            return Gate(None, "The workload is outside the typed Deployment executor.")
        if target.namespace in policy.namespace_denylist:
            return Gate(None, "Namespace is read-only under policy.")
        if not valid_name(target.namespace) or not valid_name(target.workload):
            return Gate(None, "The workload is outside the typed Deployment executor.")
    else:
        try:
            validate_safe_id(item.app, "app")
        except ValueError as exc:
            return Gate(None, str(exc))

    if snapshot is None:
        return Gate(None, "Current workload state could not be verified.")
    if action != playbook_action(config, item):
        return Gate(None, "The proposed mutation does not match the trusted remediation for this signal.")
    if item.action_attempts >= policy.max_attempts_per_incident:
        return Gate(None, "Incident attempt limit reached.")
    if len(history) >= policy.max_heals_per_workload_per_hour:
        return Gate(None, "Workload hourly mutation limit reached.")
    if history and now().timestamp() - history[0] < policy.cooldown_seconds:
        return Gate(None, "Workload mutation cooldown is active.")
    if params.replicas is not None and action != "scale_up":
        return Gate(None, "The action does not accept a replica parameter.")
    if params.memory_limit is not None and action != "increase_memory_limit":
        return Gate(None, "The action does not accept a memory parameter.")

    if action == "rollback":
        if item.action_attempts:
            return Gate(None, "Rollback already ran for this incident. Another undo could restore the failing revision.")
        if not snapshot.previous_revision:
            return Gate(None, "No previous deployment revision exists.")
        return Gate(Plan(action, revision=snapshot.previous_revision))
    if action == "scale_up":
        desired = snapshot.desired + 1
        if desired > policy.max_replicas or desired < 2:
            return Gate(None, "Scaling is outside the replica limits.")
        if params.replicas is not None and params.replicas != desired:
            return Gate(None, "A scale-up may add exactly one replica.")
        return Gate(Plan(action, replicas=desired))
    if action == "increase_memory_limit":
        container = item.container
        if container is None and len(snapshot.containers) == 1:
            container = next(iter(snapshot.containers))
        if item.env_type == "kubernetes":
            if not valid_name(container) or container not in snapshot.containers:
                return Gate(None, "No unambiguous affected container exists.")
        elif container is None or container not in snapshot.containers:
            return Gate(None, "No memory target metadata exists in current snapshot.")
        raw = snapshot.containers[container].get("resources", {}).get("limits", {}).get("memory")
        if not raw:
            return Gate(None, "The affected workload has no existing memory limit.")
        try:
            current = memory_bytes(raw)
            cap = memory_bytes(policy.max_memory)
            floor = memory_bytes(policy.oom_minimum_limit)
            upper = min(cap, max(current * 2, floor))
            requested = memory_bytes(params.memory_limit) if params.memory_limit else upper
            selected = min(upper, requested) // MIB
        except ValueError as exc:
            return Gate(None, str(exc))
        if current <= 0 or selected * MIB <= current:
            return Gate(None, "No safe memory increase remains under policy.")
        return Gate(Plan(action, memory_limit=f"{selected}Mi", container=container))
    return Gate(Plan(action))
