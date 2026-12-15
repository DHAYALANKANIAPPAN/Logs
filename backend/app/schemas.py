import re
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Severity = Literal["CRITICAL", "HIGH", "WARNING"]
Action = Literal["restart_service", "scale_up", "rollback", "increase_memory_limit", "escalate_to_dev"]
Status = Literal[
    "detected", "diagnosing", "judging", "awaiting_approval",
    "healing", "verifying", "resolved", "escalated", "failed",
]
Kind = Literal["Deployment", "StatefulSet", "DaemonSet", "Unknown"]
EnvType = Literal["kubernetes", "docker", "vm"]
ExecutorType = Literal["k8s", "agent:docker", "agent:systemd"]
AppStatus = Literal[
    "pending_telemetry", "connected", "healthy",
    "degraded", "critical", "healing", "connector_offline",
]
ActionStatus = Literal["pending", "delivered", "ok", "failed", "rejected", "expired"]
Progress = Literal["pending", "running", "done", "failed", "skipped"]
Phase = Literal["pre_heal", "post_heal"]
HealthState = Literal["ok", "unreachable", "disabled", "unconfigured", "checking"]
TERMINAL = {"resolved", "escalated", "failed"}

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
SCRAPE_TARGET_RE = re.compile(r"^[A-Za-z0-9_.-]+:[0-9]{1,5}$")
METRICS_PATH_RE = re.compile(r"^/[A-Za-z0-9_./-]{0,120}$")
LOG_PATH_RE = re.compile(r"^/[A-Za-z0-9_./*-]{1,200}$")

CAPABILITIES: dict[EnvType, list[Action]] = {
    "kubernetes": ["restart_service", "scale_up", "rollback", "increase_memory_limit", "escalate_to_dev"],
    "docker": ["restart_service", "increase_memory_limit", "escalate_to_dev"],
    "vm": ["restart_service", "increase_memory_limit", "escalate_to_dev"],
}

EXECUTOR_BY_ENV: dict[EnvType, ExecutorType] = {
    "kubernetes": "k8s",
    "docker": "agent:docker",
    "vm": "agent:systemd",
}


def now() -> datetime:
    return datetime.now(UTC)


def validate_safe_id(value: str, label: str = "identifier") -> str:
    if not isinstance(value, str) or ".." in value or not SAFE_ID_RE.fullmatch(value):
        raise ValueError(f"Invalid {label}: must match ^[A-Za-z0-9][A-Za-z0-9_.-]{{0,62}}$ without '..'")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SettingsPatch(StrictModel):
    autoheal_enabled: bool | None = None
    dry_run: bool | None = None
    require_approval: bool | None = None
    llm_enabled: bool | None = None
    webhook_url: str | None = Field(default=None, max_length=500)

    @field_validator("webhook_url")
    @classmethod
    def check_webhook(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return value
        if not value.startswith(("http://", "https://")) or any(ch.isspace() for ch in value):
            raise ValueError("webhook_url must be an http:// or https:// URL")
        return value


class Settings(StrictModel):
    autoheal_enabled: bool = True
    dry_run: bool = False
    require_approval: bool = False
    llm_enabled: bool = True
    webhook_url: str | None = None


class EnableAutoheal(StrictModel):
    enabled: bool


class TenantCreate(StrictModel):
    name: str = Field(min_length=1, max_length=63)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return validate_safe_id(value, "tenant name")


class TenantView(BaseModel):
    id: str
    name: str
    settings: Settings
    created_at: datetime


class TenantCreated(BaseModel):
    tenant: TenantView
    admin_token: str


class KubernetesTarget(StrictModel):
    namespace: str
    workload: str
    kind: Literal["Deployment"] = "Deployment"

    @field_validator("namespace")
    @classmethod
    def check_ns(cls, value: str) -> str:
        return validate_safe_id(value, "namespace")

    @field_validator("workload")
    @classmethod
    def check_workload(cls, value: str) -> str:
        return validate_safe_id(value, "workload")


class DockerTarget(StrictModel):
    container_name: str

    @field_validator("container_name")
    @classmethod
    def check_container(cls, value: str) -> str:
        return validate_safe_id(value, "container_name")


class VMTarget(StrictModel):
    unit: str
    log_paths: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("unit")
    @classmethod
    def check_unit(cls, value: str) -> str:
        return validate_safe_id(value, "unit")

    @field_validator("log_paths")
    @classmethod
    def check_log_paths(cls, values: list[str]) -> list[str]:
        for path in values:
            if ".." in path or not LOG_PATH_RE.fullmatch(path):
                raise ValueError("Invalid log path")
        return values


class MetricsTarget(StrictModel):
    scrape_target: str
    path: str = "/metrics"

    @field_validator("scrape_target")
    @classmethod
    def check_scrape_target(cls, value: str) -> str:
        if not SCRAPE_TARGET_RE.fullmatch(value):
            raise ValueError("scrape_target must be host:port")
        port = int(value.rsplit(":", 1)[1])
        if port < 1 or port > 65535:
            raise ValueError("scrape_target port out of range")
        return value

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        if ".." in value or not METRICS_PATH_RE.fullmatch(value):
            raise ValueError("Invalid metrics path")
        return value


class AppRegister(StrictModel):
    name: str = Field(min_length=1, max_length=63)
    env_type: EnvType
    target: dict[str, Any]
    metrics: MetricsTarget | None = None

    @field_validator("name")
    @classmethod
    def check_app_name(cls, value: str) -> str:
        return validate_safe_id(value, "app name")

    @model_validator(mode="after")
    def validate_target_for_env(self) -> "AppRegister":
        if self.env_type == "kubernetes":
            parsed = KubernetesTarget.model_validate(self.target)
        elif self.env_type == "docker":
            parsed = DockerTarget.model_validate(self.target)
        else:
            parsed = VMTarget.model_validate(self.target)
        self.target = parsed.model_dump()
        return self


class ConnectorStatus(BaseModel):
    last_seen: datetime | None = None
    version: str | None = None
    host: str | None = None
    logs_flowing: bool = False
    metrics_flowing: bool = False


class Pods(BaseModel):
    ready: int = 0
    total: int = 0


class Metrics(BaseModel):
    cpu_pct: float | None = None
    mem_pct: float | None = None
    restarts_1h: int = 0
    error_rate_per_min: float | None = None


class AppView(BaseModel):
    id: str
    tenant_id: str
    name: str
    env_type: EnvType
    target: dict[str, Any]
    metrics_config: MetricsTarget | None = None
    status: AppStatus = "pending_telemetry"
    connector: ConnectorStatus = Field(default_factory=ConnectorStatus)
    pods: Pods = Field(default_factory=Pods)
    metrics: Metrics = Field(default_factory=Metrics)
    last_incident_id: str | None = None
    created_at: datetime
    last_telemetry_at: datetime | None = None


class App(BaseModel):
    id: str
    name: str
    namespace: str
    kind: Kind = "Deployment"
    platform: Literal["k8s"] = "k8s"
    status: Literal["healthy", "degraded", "critical", "healing"] = "healthy"
    read_only: bool = False
    pods: Pods = Field(default_factory=Pods)
    metrics: Metrics = Field(default_factory=Metrics)
    last_incident_id: str | None = None


class OnboardingFile(BaseModel):
    path: str
    language: str
    content: str


class OnboardingBundle(BaseModel):
    token_shown_once: bool = True
    summary: str
    command: str
    files: list[OnboardingFile]
    notes: list[str] = Field(default_factory=list)


class LogEntry(BaseModel):
    ts: float
    app_id: str
    app: str
    source: str
    line: str


class AppRegistered(BaseModel):
    app: AppView
    onboarding: OnboardingBundle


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
    tenant_id: str = "default"
    app_id: str = ""
    env_type: EnvType = "kubernetes"
    target: dict[str, Any] = Field(default_factory=dict)
    executor: ExecutorType = "k8s"
    supported_actions: list[Action] = Field(default_factory=lambda: list(CAPABILITIES["kubernetes"]))
    recurrence: int = 0
    app: str
    namespace: str = "default"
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
    def target_key(self) -> str:
        return self.app_id or self.workload_id or f"{self.namespace}/{self.app}"

    def kubernetes_target(self) -> KubernetesTarget:
        if self.env_type != "kubernetes" or self.kind != "Deployment":
            raise ValueError("Typed remediation requires a Kubernetes Deployment")
        return KubernetesTarget.model_validate(self.target or {"namespace": self.namespace, "workload": self.app})

    @property
    def kubernetes_key(self) -> str:
        target = self.kubernetes_target()
        return f"{target.namespace}/{target.workload}"


class Stats(BaseModel):
    apps_total: int
    apps_healthy: int
    open_incidents: int
    resolved_today: int
    avg_heal_seconds: float
    autoheal_enabled: bool
    ai_diagnosed_pct: float
    escalated_today: int


class Health(BaseModel):
    backend: HealthState = "ok"
    prometheus: HealthState
    loki: HealthState
    groq: HealthState
    cluster: HealthState


class AgentHeartbeat(StrictModel):
    version: str = Field(min_length=1, max_length=64)
    host: str = Field(min_length=1, max_length=128)
    env_type: Literal["docker", "vm"]
    targets: list[str] = Field(default_factory=list, max_length=20)
    capabilities: list[Action] = Field(default_factory=list, max_length=10)


class AgentActionMessage(BaseModel):
    id: str
    incident_id: str
    action_type: Action
    env_type: Literal["docker", "vm"]
    target: dict[str, Any]
    params: dict[str, Any] = Field(default_factory=dict)
    expires_at: datetime


class AgentActionResult(StrictModel):
    status: Literal["ok", "failed", "rejected"]
    detail: str = Field(default="", max_length=1000)
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)


class Ack(BaseModel):
    accepted: bool = True
    detail: str = ""
