from dataclasses import dataclass, field
from typing import Protocol

from ..schemas import Action, App, Incident, Rollout


@dataclass(frozen=True)
class Plan:
    action: Action
    replicas: int | None = None
    memory_limit: str | None = None
    container: str | None = None
    revision: int | None = None


@dataclass
class Snapshot:
    revision: int = 0
    current_image: str | None = None
    previous_image: str | None = None
    previous_revision: int | None = None
    rollout_age: int = 0
    desired: int = 0
    available: int = 0
    containers: dict[str, dict] = field(default_factory=dict)
    restarts: dict[str, int] = field(default_factory=dict)
    pods: set[str] = field(default_factory=set)
    resource_version: str | None = None

    def rollout(self) -> Rollout | None:
        if not self.revision:
            return None
        return Rollout(revision=self.revision, age_seconds=self.rollout_age,
                       previous_image=self.previous_image, current_image=self.current_image)


@dataclass(frozen=True)
class Sample:
    labels: dict[str, str]
    value: float


@dataclass(frozen=True)
class LogLine:
    namespace: str
    pod: str
    container: str | None
    ts: float
    text: str


@dataclass
class Inventory:
    apps: dict[str, App] = field(default_factory=dict)
    owners: dict[tuple[str, str], str] = field(default_factory=dict)
    replica_sets: set[tuple[str, str]] = field(default_factory=set)
    pods: set[tuple[str, str]] = field(default_factory=set)


class DiscoveryProvider(Protocol):
    async def discover(self) -> Inventory: ...


class Remediator(Protocol):
    async def snapshot(self, incident: Incident) -> Snapshot: ...
    async def apply(self, incident: Incident, plan: Plan, dry_run: bool = False) -> str: ...
