import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import Field

from .schemas import Action, EnvType, Settings, Severity, StrictModel

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "backend/config"
DEFAULT_MODELS = "openai/gpt-oss-120b,qwen/qwen3-32b,openai/gpt-oss-20b,llama-3.1-8b-instant"


def read_yaml(name: str):
    with (CONFIG / name).open(encoding="utf-8") as source:
        return yaml.safe_load(source)


class Policy(StrictModel):
    allowed_actions: set[Action]
    namespace_denylist: set[str]
    max_replicas: int = Field(ge=1)
    max_memory: str
    cooldown_seconds: int = Field(ge=0)
    max_attempts_per_incident: int = Field(ge=1, le=2)
    max_heals_per_workload_per_hour: int = Field(ge=1)
    require_approval: bool
    show_system_apps: bool
    verify_delay_seconds: int = Field(ge=15, le=30)
    oom_minimum_limit: str
    pre_heal: list[Literal["audit_log", "snapshot_state", "notify_webhook"]]
    post_heal: list[Literal["audit_log", "notify_webhook", "escalation"]]


class Rule(StrictModel):
    id: str
    severity: Severity
    query: str | None = None
    log_query: str | None = None
    matched: str
    for_seconds: int = Field(default=0, ge=0)


class LogPattern(StrictModel):
    regex: str
    severity: Severity


class Playbook(StrictModel):
    action: Action
    root_cause: str
    recommended_action: str
    alternate: Action | None = None
    rollout_window_seconds: int | None = None


def env_flag(key: str, default: bool) -> bool:
    value = os.getenv(key)
    if value is None:
        return default
    if value.lower() not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
        raise ValueError(f"{key} must be a boolean")
    return value.lower() in {"true", "1", "yes", "on"}


def _parse_rules(raw: dict) -> tuple[dict[EnvType, list[Rule]], dict, dict]:
    if "environments" in raw:
        env_rules = {
            env: [Rule.model_validate(item) for item in items]
            for env, items in raw["environments"].items()
        }
    else:
        k8s_rules = [Rule.model_validate(value) for value in raw["rules"]]
        env_rules = {"kubernetes": k8s_rules, "docker": [], "vm": []}
    return env_rules, raw.get("measurements", {}), raw.get("thresholds", {})


class Config:
    def __init__(self):
        load_dotenv(ROOT / ".env")
        self.policy = Policy.model_validate(read_yaml("guardrails.yaml"))
        platform_namespace = os.getenv("AUTOHEAL_NAMESPACE", "autoheal")
        self.policy.namespace_denylist.add(platform_namespace)
        self.env_rules, self.measurements, self.thresholds = _parse_rules(read_yaml("rules.yaml"))
        self.rules = self.env_rules.get("kubernetes", [])
        log_config = read_yaml("log_patterns.yaml")
        self.log_window = int(log_config["window_seconds"])
        self.log_for = int(log_config["for_seconds"])
        self.patterns = [LogPattern.model_validate(item) for item in log_config["patterns"]]
        self.playbooks = {key: Playbook.model_validate(value) for key, value in read_yaml("playbooks.yaml").items()}
        self.prometheus = os.getenv("PROMETHEUS_URL", "http://127.0.0.1:9090").rstrip("/")
        self.loki = os.getenv("LOKI_URL", "http://127.0.0.1:3100").rstrip("/")
        self.public_url = os.getenv("AUTOHEAL_PUBLIC_URL", "http://host.docker.internal:8000").rstrip("/")
        default_vm_url = self.public_url.replace("://host.docker.internal", "://127.0.0.1")
        self.vm_public_url = os.getenv("AUTOHEAL_VM_URL", default_vm_url).rstrip("/")
        self.docker_host_network = env_flag(
            "AUTOHEAL_DOCKER_HOST_NETWORK",
            os.uname().sysname == "Linux" and "microsoft" not in os.uname().release.lower(),
        )
        self.agent_action_timeout = int(os.getenv("AUTOHEAL_AGENT_TIMEOUT", "60"))
        self.data_dir = Path(os.getenv("AUTOHEAL_DATA_DIR", str(ROOT / "data")))
        self.alert_webhook = os.getenv("ALERT_WEBHOOK_URL", "").strip()
        self.groq_key = os.getenv("GROQ_API_KEY", "").strip()
        self.groq_models = [item.strip() for item in os.getenv("GROQ_MODELS", DEFAULT_MODELS).split(",") if item.strip()]
        raw_origins = os.getenv("AUTOHEAL_CORS_ORIGINS", "")
        self.origins = [o.strip() for o in raw_origins.split(",") if o.strip()] or [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
        if origin := os.getenv("FRONTEND_ORIGIN"):
            if origin not in self.origins:
                self.origins.append(origin)
        self.settings = Settings(
            dry_run=env_flag("AUTOHEAL_DRY_RUN", False),
            llm_enabled=env_flag("LLM_ENABLED", True),
            require_approval=self.policy.require_approval,
        )
