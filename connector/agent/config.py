from __future__ import annotations

import os
import re
from dataclasses import dataclass
from decimal import Decimal

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
QUANTITY_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(Ki|Mi|Gi|k|M|G|m)?$")
SUFFIXES = {
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
    "k": 1000,
    "M": 10**6,
    "G": 10**9,
    "m": 10**6,
}


def validate_id(value: str, label: str = "target") -> str:
    if not value or ".." in value or not SAFE_ID_RE.fullmatch(value):
        raise ValueError(f"Unsafe {label}: {value!r}")
    return value


def parse_memory_bytes(raw: str) -> int:
    match = QUANTITY_RE.fullmatch(raw.strip())
    if not match:
        raise ValueError(f"Unsupported memory quantity: {raw!r}")
    num, suffix = match.groups()
    return int(Decimal(num) * SUFFIXES.get(suffix or "", 1))


@dataclass(frozen=True)
class AgentConfig:
    saas_url: str
    token: str
    env_type: str
    target: str
    app_name: str
    allowed_actions: frozenset[str]
    max_memory_bytes: int
    metrics_port: int = 9877
    poll_wait: int = 20
    version: str = "0.2.0"

    @classmethod
    def from_env(cls) -> "AgentConfig":
        env_type = os.environ["AUTOHEAL_ENV_TYPE"].strip().lower()
        if env_type not in {"docker", "vm"}:
            raise ValueError(f"Unsupported AUTOHEAL_ENV_TYPE: {env_type}")
        target_key = "AUTOHEAL_TARGET_CONTAINER" if env_type == "docker" else "AUTOHEAL_TARGET_UNIT"
        target = validate_id(os.environ[target_key].strip(), target_key)
        app_name = validate_id(os.environ.get("AUTOHEAL_APP_NAME", target).strip(), "AUTOHEAL_APP_NAME")
        raw_actions = os.environ.get("AUTOHEAL_ALLOWED_ACTIONS", "restart_service,increase_memory_limit")
        allowed = frozenset(a.strip() for a in raw_actions.split(",") if a.strip())
        max_mem = parse_memory_bytes(os.environ.get("AUTOHEAL_MAX_MEMORY", "1Gi"))
        return cls(
            saas_url=os.environ["AUTOHEAL_URL"].strip().rstrip("/"),
            token=os.environ["AUTOHEAL_TOKEN"].strip(),
            env_type=env_type,
            target=target,
            app_name=app_name,
            allowed_actions=allowed,
            max_memory_bytes=max_mem,
            metrics_port=int(os.environ.get("AUTOHEAL_METRICS_PORT", "9877")),
            poll_wait=int(os.environ.get("AUTOHEAL_POLL_WAIT", "20")),
        )
