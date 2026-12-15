import asyncio

from backend.app.observer import Observer
from backend.app.providers.base import Snapshot
from backend.app.schemas import Check, Incident, Verification, now


async def verify(observer: Observer, incident: Incident, before: Snapshot, remediator=None) -> Verification:
    base = incident.healed_at.timestamp() if incident.healed_at else now().timestamp()
    provider = remediator or observer.provider
    if incident.env_type != "kubernetes" and hasattr(observer, "verify_remote"):
        return await observer.verify_remote(incident, before, base, provider)

    workload = incident.kubernetes_key
    namespace = incident.kubernetes_target().namespace
    results = await asyncio.gather(
        provider.snapshot(incident),
        observer.provider.discover(),
        observer.provider.logs({"namespace": namespace}, base, limit=200),
        return_exceptions=True,
    )
    live, inventory, logs = results
    checks = []
    if isinstance(live, Exception) or isinstance(inventory, Exception) or workload not in inventory.apps:
        checks.append(Check(name="replicas_available", passed=False, detail="Fresh workload state was unavailable from Kubernetes or Prometheus."))
    else:
        pods = inventory.apps[workload].pods
        ready = live.available == live.desired and pods.ready == pods.total == live.desired
        checks.append(Check(name="replicas_available", passed=ready,
                            detail=f"Kubernetes {live.available}/{live.desired}; Prometheus {pods.ready}/{pods.total}."))
    if isinstance(live, Exception):
        checks.append(Check(name="new_restarts", passed=False, detail="Could not read current restart counters."))
    else:
        new = sum(max(0, count - before.restarts.get(key, 0)) for key, count in live.restarts.items())
        checks.append(Check(name="new_restarts", passed=new == 0, detail=f"{new} new restarts on active pods."))
    try:
        if isinstance(inventory, Exception):
            raise inventory
        fires = await observer.still_fires(incident, inventory)
        checks.append(Check(name="original_rule", passed=not fires,
                            detail="The original rule still matches." if fires else "The original rule has cleared."))
    except Exception:
        checks.append(Check(name="original_rule", passed=False, detail="The original rule could not be re-evaluated."))
    if isinstance(logs, Exception) or isinstance(live, Exception):
        checks.append(Check(name="error_logs", passed=False, detail="Could not verify new workload logs."))
    else:
        errors = sum(1 for line in logs if line.pod in live.pods and observer.matching_log(line.text))
        checks.append(Check(name="error_logs", passed=errors == 0, detail=f"{errors} new error patterns on active pods."))
    return Verification(status="passed" if all(item.passed for item in checks) else "failed",
                        attempt=incident.action_attempts, checked_at=now(), checks=checks)
