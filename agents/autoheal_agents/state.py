from pydantic import BaseModel

from backend.app.providers.base import Plan, Snapshot
from backend.app.schemas import Incident, Settings


class HealingState(BaseModel):
    incident: Incident
    settings: Settings
    snapshot: Snapshot | None = None
    plan: Plan | None = None
    reason: str = ""
    resolution: str = "escalated"
    verified: bool = False
