from backend.app.providers.base import Plan, Remediator
from backend.app.schemas import Incident


async def execute(provider: Remediator, incident: Incident, plan: Plan, dry_run: bool) -> str:
    if plan.action == "escalate_to_dev":
        return "Escalated to the workload owner."
    return await provider.apply(incident, plan, dry_run=dry_run)
