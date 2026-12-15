from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from typing import Any

from .config import AgentConfig, parse_memory_bytes, validate_id


def _parse_iso(ts: str | datetime) -> datetime:
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class ActionExecutor:
    def __init__(self, cfg: AgentConfig, docker_client=None):
        self.cfg = cfg
        self.docker = docker_client

    def validate_action(self, msg: dict[str, Any]) -> str | None:
        action = msg.get("action_type")
        if action not in self.cfg.allowed_actions:
            return f"Action {action!r} is not in the agent local allowlist."
        if msg.get("env_type") != self.cfg.env_type:
            return "Action env_type does not match local agent configuration."
        target = msg.get("target") or {}
        expected_key = "container_name" if self.cfg.env_type == "docker" else "unit"
        target_name = target.get(expected_key)
        try:
            validate_id(str(target_name or ""), expected_key)
        except ValueError as exc:
            return str(exc)
        if target_name != self.cfg.target:
            return f"Target {target_name!r} is outside this agent's allowlist ({self.cfg.target!r})."
        expires_at = msg.get("expires_at")
        if expires_at and _parse_iso(expires_at) < datetime.now(UTC):
            return "Action expired before execution."
        if action == "increase_memory_limit":
            raw_mem = (msg.get("params") or {}).get("memory_limit")
            if not raw_mem:
                return "Missing memory_limit parameter."
            try:
                mem_bytes = parse_memory_bytes(str(raw_mem))
            except ValueError as exc:
                return str(exc)
            if mem_bytes <= 0 or mem_bytes > self.cfg.max_memory_bytes:
                return f"Requested memory {raw_mem} exceeds agent cap ({self.cfg.max_memory_bytes} bytes)."
        return None

    def execute(self, msg: dict[str, Any]) -> dict[str, Any]:
        if reason := self.validate_action(msg):
            return {"status": "rejected", "detail": reason, "before": {}, "after": {}}

        action = msg["action_type"]
        if self.cfg.env_type == "docker":
            return self._execute_docker(action, msg.get("params") or {})
        return self._execute_vm(action, msg.get("params") or {})

    def _execute_docker(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        assert self.docker is not None
        try:
            container = self.docker.containers.get(self.cfg.target)
            container.reload()
            before = {
                "status": container.status,
                "memory": container.attrs.get("HostConfig", {}).get("Memory", 0),
                "oom_killed": container.attrs.get("State", {}).get("OOMKilled", False),
            }
            if action == "restart_service":
                container.restart(timeout=15)
            elif action == "increase_memory_limit":
                limit_bytes = parse_memory_bytes(str(params["memory_limit"]))
                container.update(mem_limit=limit_bytes, memswap_limit=limit_bytes)
                container.reload()
                if container.status != "running":
                    container.start()
            else:
                return {"status": "rejected", "detail": f"Unsupported action {action}", "before": before, "after": {}}

            container.reload()
            after = {
                "status": container.status,
                "memory": container.attrs.get("HostConfig", {}).get("Memory", 0),
                "oom_killed": container.attrs.get("State", {}).get("OOMKilled", False),
            }
            return {"status": "ok", "detail": f"Executed {action} on {self.cfg.target}", "before": before, "after": after}
        except Exception as exc:
            return {"status": "failed", "detail": f"Docker operation failed: {exc}", "before": {}, "after": {}}

    def _execute_vm(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        unit = validate_id(self.cfg.target, "unit")
        before = self._systemctl_state(unit)
        try:
            if action == "restart_service":
                subprocess.run(["systemctl", "restart", unit], shell=False, check=True, timeout=20, capture_output=True, text=True)
            elif action == "increase_memory_limit":
                limit_bytes = parse_memory_bytes(str(params["memory_limit"]))
                subprocess.run(
                    ["systemctl", "set-property", "--runtime", unit, f"MemoryMax={limit_bytes}"],
                    shell=False,
                    check=True,
                    timeout=15,
                    capture_output=True,
                    text=True,
                )
                subprocess.run(["systemctl", "restart", unit], shell=False, check=True, timeout=20, capture_output=True, text=True)
            else:
                return {"status": "rejected", "detail": f"Unsupported action {action}", "before": before, "after": {}}
            after = self._systemctl_state(unit)
            return {"status": "ok", "detail": f"Executed {action} on {unit}", "before": before, "after": after}
        except Exception as exc:
            return {"status": "failed", "detail": f"Systemd operation failed: {exc}", "before": before, "after": {}}

    @staticmethod
    def _systemctl_state(unit: str) -> dict[str, Any]:
        proc = subprocess.run(
            ["systemctl", "show", unit, "-p", "ActiveState,MemoryMax,NRestarts"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        out: dict[str, Any] = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
        return out
