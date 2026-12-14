from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["CRITICAL", "HIGH", "WARNING"]
Action = Literal["restart_service", "scale_up", "rollback", "increase_memory_limit", "escalate_to_dev"]
Status = Literal["detected", "diagnosing", "judging", "awaiting_approval", "healing", "verifying", "resolved", "escalated", "failed"]
Kind = Literal["Deployment", "StatefulSet", "DaemonSet", "Unknown"]
Progress = Literal["pending", "running", "done", "failed", "skipped"]
Phase = Literal["pre_heal", "post_heal"]
HealthState = Literal["ok", "unreachable", "disabled", "unconfigured", "checking"]
TERMINAL = {"resolved", "escalated", "failed"}


def now() -> datetime:
    return datetime.now(UTC)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Workload(BaseModel):
    id: str
    name: str
    namespace: str
    kind: Kind = "Deployment"
    platform: Literal["k8s"] = "k8s"
    status: Literal["healthy", "degraded", "critical", "healing"] = "healthy"
    read_only: bool = False


class Pods(BaseModel):
    ready: int = 0
    total: int = 0


class Metrics(BaseModel):
    cpu_pct: float | None = None
    mem_pct: float | None = None
    restarts_1h: int = 0
    error_rate_per_min: float | None = None


class App(Workload):
    pods: Pods
    metrics: Metrics = Field(default_factory=Metrics)
    last_incident_id: str | None = None


class Rollout(BaseModel):
    revision: int
    age_seconds: int
    previous_image: str | None = None
    current_image: str | None = None


class Evidence(BaseModel):
    logs: list[str] = Field(default_factory=list)
    metrics: dict[str, float | int | str | None] = Field(default_factory=dict)
    rollout: Rollout | None = None
    matched_pattern: str | None = None


class Signal(BaseModel):
    type: Literal["metric_threshold", "log_pattern"]
    rule_id: str
    matched: str


class ActionParams(StrictModel):
    replicas: int | None = Field(default=None, strict=True, ge=1)
    memory_limit: str | None = Field(default=None, max_length=32)


class ProposedDiagnosis(StrictModel):
    severity: Severity
    root_cause: str = Field(min_length=1, max_length=1000)
    recommended_action: str = Field(min_length=1, max_length=500)
    action_type: Action
    action_params: ActionParams = Field(default_factory=ActionParams)
    confidence_score: float = Field(ge=0, le=1, allow_inf_nan=False)


class ModelAttempt(BaseModel):
    model: str
    error: str | None = None


class Diagnosis(ProposedDiagnosis):
    model_used: str | None = None
    source: Literal["ai", "rule_fallback"]
    attempts: list[ModelAttempt] = Field(default_factory=list)
    latency_ms: int | None = None


class ProposedVerdict(StrictModel):
    verdict: Literal["APPROVE", "REJECT", "MODIFY"]
    score: float = Field(ge=0, le=1, allow_inf_nan=False)
    blast_radius: Literal["LOW", "MEDIUM", "HIGH"]
    reasoning: str = Field(min_length=1, max_length=1000)
    modified_action_type: Action | None = None
    modified_params: ActionParams | None = None


class Judge(ProposedVerdict):
    model_used: str | None = None
    source: Literal["ai", "policy_fallback"]
    policy_note: str | None = None
    attempts: list[ModelAttempt] = Field(default_factory=list)
    latency_ms: int | None = None


class HookResult(BaseModel):
    ts: datetime = Field(default_factory=now)
    phase: Phase
    name: str
    status: Progress
    detail: str = ""


class Step(BaseModel):
    ts: datetime = Field(default_factory=now)
    step: str
    status: Progress
    detail: str = ""
    stage: str | None = None


class Check(BaseModel):
    name: str
    passed: bool
    detail: str


class Verification(BaseModel):
    status: Literal["pending", "passed", "failed"] = "pending"
    attempt: int = 0
    checked_at: datetime | None = None
    checks: list[Check] = Field(default_factory=list)


class Incident(BaseModel):
    id: str = Field(default_factory=lambda: f"inc-{uuid4().hex[:12]}")
    app: str
    namespace: str
    kind: Kind = "Deployment"
    workload_id: str = ""
    pod: str | None = None
    container: str | None = None
    detected_at: datetime = Field(default_factory=now)
    healed_at: datetime | None = None
    resolved_at: datetime | None = None
    time_to_heal_seconds: float | None = None
    status: Status = "detected"
    severity: Severity
    signal: Signal
    evidence: Evidence = Field(default_factory=Evidence)
    diagnosis: Diagnosis | None = None
    judge: Judge | None = None
    hooks: list[HookResult] = Field(default_factory=list)
    healing_steps: list[Step] = Field(default_factory=list)
    verification: Verification = Field(default_factory=Verification)
    verified: bool = False
    resolution: str | None = None
    outcome_reason: str | None = None
    approved: bool = False
    action_attempts: int = 0
    executed_action: Action | None = None

    @property
    def target(self) -> str:
        return self.workload_id or f"{self.namespace}/{self.app}"


class Stats(BaseModel):
    apps_total: int
    apps_healthy: int
    open_incidents: int
    resolved_today: int
    avg_heal_seconds: float
    autoheal_enabled: bool
    ai_diagnosed_pct: float
    escalated_today: int


class SettingsPatch(StrictModel):
    autoheal_enabled: bool | None = None
    dry_run: bool | None = None
    require_approval: bool | None = None
    llm_enabled: bool | None = None


class Settings(StrictModel):
    autoheal_enabled: bool = True
    dry_run: bool = False
    require_approval: bool = False
    llm_enabled: bool = True


class EnableAutoheal(StrictModel):
    enabled: bool


class Health(BaseModel):
    backend: HealthState = "ok"
    prometheus: HealthState
    loki: HealthState
    groq: HealthState
    cluster: HealthState


class ScenarioView(BaseModel):
    id: str
    label: str
    description: str
    target: str
    expected_detection: str
    expected_action: Action
    active: bool = False


class Simulate(StrictModel):
    scenario: str = Field(min_length=1, max_length=60)
    target_app: str = Field(min_length=1, max_length=190)


class Ack(BaseModel):
    accepted: bool = True
    detail: str = ""
