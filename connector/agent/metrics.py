from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from prometheus_client import Gauge

from .config import AgentConfig

TARGET_UP = Gauge("autoheal_target_up", "1 if target is running or active")
RESTARTS_TOTAL = Gauge("autoheal_target_restarts_total", "Total container or unit restarts observed")
OOM_KILLED = Gauge("autoheal_target_oom_killed", "1 if last stop was caused by OOM kill")
EXIT_CODE = Gauge("autoheal_target_exit_code", "Last exit code of the target")
MEMORY_BYTES = Gauge("autoheal_target_memory_bytes", "Current target memory usage in bytes")
MEMORY_LIMIT_BYTES = Gauge("autoheal_target_memory_limit_bytes", "Configured target memory limit in bytes")
CPU_RATIO = Gauge("autoheal_target_cpu_ratio", "Current CPU usage ratio against limit or 1 core")
AGENT_INFO = Gauge("autoheal_agent_info", "Connector agent heartbeat", ["version"])


@dataclass
class TargetState:
    up: bool = False
    restarts: int = 0
    oom_killed: bool = False
    exit_code: int = 0
    memory_bytes: int = 0
    memory_limit_bytes: int = 0
    cpu_ratio: float = 0.0
    started_at: str = ""


class MetricsCollector:
    def __init__(self, cfg: AgentConfig, docker_client=None):
        self.cfg = cfg
        self.docker = docker_client
        self._last_started_at: str | None = None
        self._observed_starts: int = 0
        self._last_oom: bool = False
        self._last_vm_cpu_ns: int | None = None
        self._last_vm_cpu_ts: float | None = None
        AGENT_INFO.labels(version=cfg.version).set(1)

    def _collect_docker(self) -> TargetState:
        assert self.docker is not None
        try:
            container = self.docker.containers.get(self.cfg.target)
            container.reload()
            attrs = container.attrs
        except Exception:
            return TargetState(up=False, restarts=self._observed_starts, oom_killed=self._last_oom)

        state = attrs.get("State", {})
        host_cfg = attrs.get("HostConfig", {})
        running = bool(state.get("Running", False))
        started_at = str(state.get("StartedAt", ""))
        docker_restarts = int(attrs.get("RestartCount", 0) or 0)
        if self._last_started_at is not None and started_at and started_at != self._last_started_at:
            self._observed_starts += 1
        if started_at:
            self._last_started_at = started_at
        restarts = max(docker_restarts, self._observed_starts)

        oom_killed = bool(state.get("OOMKilled", False))
        if oom_killed:
            self._last_oom = True
        elif running:
            # Clear stale OOM flag once the container is running after a limit increase or restart.
            self._last_oom = False
        exit_code = int(state.get("ExitCode", 0) or 0)
        mem_limit = int(host_cfg.get("Memory", 0) or 0)
        mem_usage = 0
        cpu_ratio = 0.0

        if running:
            try:
                stats = container.stats(stream=False)
                mem_usage = int(stats.get("memory_stats", {}).get("usage", 0) or 0)
                if mem_limit == 0:
                    mem_limit = int(stats.get("memory_stats", {}).get("limit", 0) or 0)
                cpu_stats = stats.get("cpu_stats", {})
                pre_cpu = stats.get("precpu_stats", {})
                cpu_delta = float(cpu_stats.get("cpu_usage", {}).get("total_usage", 0) - pre_cpu.get("cpu_usage", {}).get("total_usage", 0))
                sys_delta = float(cpu_stats.get("system_cpu_usage", 0) - pre_cpu.get("system_cpu_usage", 0))
                online_cpus = int(cpu_stats.get("online_cpus") or len(cpu_stats.get("cpu_usage", {}).get("percpu_usage") or []) or 1)
                if sys_delta > 0 and cpu_delta >= 0:
                    cores_used = (cpu_delta / sys_delta) * online_cpus
                    nano_cpus = int(host_cfg.get("NanoCpus", 0) or 0)
                    cpu_quota = int(host_cfg.get("CpuQuota", 0) or 0)
                    cpu_period = int(host_cfg.get("CpuPeriod", 100000) or 100000)
                    limit_cores = (nano_cpus / 1e9) if nano_cpus > 0 else ((cpu_quota / cpu_period) if cpu_quota > 0 else 1.0)
                    cpu_ratio = max(0.0, cores_used / max(limit_cores, 0.01))
            except Exception:
                pass

        return TargetState(
            up=running,
            restarts=restarts,
            oom_killed=oom_killed,
            exit_code=exit_code,
            memory_bytes=mem_usage,
            memory_limit_bytes=mem_limit,
            cpu_ratio=cpu_ratio,
            started_at=started_at,
        )

    @staticmethod
    def _read_proc_cpu_ns(pid: str) -> int | None:
        if not pid.isdigit() or int(pid) <= 0:
            return None
        stat_file = Path(f"/proc/{pid}/stat")
        if not stat_file.is_file():
            return None
        text = stat_file.read_text(encoding="utf-8", errors="ignore")
        rparen = text.rfind(")")
        if rparen == -1:
            return None
        fields = text[rparen + 2:].split()
        # fields[11] = utime, fields[12] = stime (14th and 15th fields in /proc/[pid]/stat)
        if len(fields) <= 12 or not (fields[11].isdigit() and fields[12].isdigit()):
            return None
        ticks = int(fields[11]) + int(fields[12])
        hz = os.sysconf("SC_CLK_TCK") or 100
        return int((ticks / hz) * 1_000_000_000)

    def _vm_cpu_ratio(self, active: bool, props: dict[str, str]) -> float:
        if not active:
            self._last_vm_cpu_ns = None
            self._last_vm_cpu_ts = None
            return 0.0
        raw_ns = props.get("CPUUsageNSec", "")
        cpu_ns = int(raw_ns) if raw_ns.isdigit() else self._read_proc_cpu_ns(props.get("MainPID", "0"))
        now_ts = time.monotonic()
        ratio = 0.0
        if (
            cpu_ns is not None
            and self._last_vm_cpu_ns is not None
            and self._last_vm_cpu_ts is not None
            and now_ts > self._last_vm_cpu_ts
            and cpu_ns >= self._last_vm_cpu_ns
        ):
            ratio = (cpu_ns - self._last_vm_cpu_ns) / ((now_ts - self._last_vm_cpu_ts) * 1_000_000_000)
        self._last_vm_cpu_ns = cpu_ns
        self._last_vm_cpu_ts = now_ts
        return max(0.0, ratio)

    def _collect_vm(self) -> TargetState:
        proc = subprocess.run(
            [
                "systemctl",
                "show",
                self.cfg.target,
                "-p",
                "ActiveState,SubState,MainPID,NRestarts,MemoryCurrent,MemoryMax,CPUUsageNSec,Result,ExecMainStatus,ActiveEnterTimestamp",
            ],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            self._last_vm_cpu_ns = None
            self._last_vm_cpu_ts = None
            return TargetState(up=False, restarts=self._observed_starts)
        props: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k.strip()] = v.strip()
        active = props.get("ActiveState") == "active"
        n_restarts = int(props.get("NRestarts", "0") or 0)
        started_at = props.get("ActiveEnterTimestamp", "")
        if self._last_started_at is not None and started_at and started_at != self._last_started_at:
            self._observed_starts += 1
        if started_at:
            self._last_started_at = started_at
        restarts = max(n_restarts, self._observed_starts)
        oom = props.get("Result") == "oom-kill"
        exit_code = int(props.get("ExecMainStatus", "0") or 0)

        mem_current_raw = props.get("MemoryCurrent", "")
        mem_usage = int(mem_current_raw) if mem_current_raw.isdigit() else 0
        if mem_usage == 0:
            pid = props.get("MainPID", "0")
            if pid.isdigit() and int(pid) > 0:
                status_file = Path(f"/proc/{pid}/status")
                if status_file.is_file():
                    for line in status_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if line.startswith("VmRSS:"):
                            parts = line.split()
                            if len(parts) >= 2 and parts[1].isdigit():
                                mem_usage = int(parts[1]) * 1024
                            break
        mem_max_raw = props.get("MemoryMax", "")
        mem_limit = int(mem_max_raw) if mem_max_raw.isdigit() else 0
        cpu_ratio = self._vm_cpu_ratio(active, props)
        return TargetState(
            up=active,
            restarts=restarts,
            oom_killed=oom,
            exit_code=exit_code,
            memory_bytes=mem_usage,
            memory_limit_bytes=mem_limit,
            cpu_ratio=cpu_ratio,
            started_at=started_at,
        )

    def refresh(self) -> TargetState:
        state = self._collect_docker() if self.cfg.env_type == "docker" else self._collect_vm()
        TARGET_UP.set(1 if state.up else 0)
        RESTARTS_TOTAL.set(state.restarts)
        OOM_KILLED.set(1 if state.oom_killed else 0)
        EXIT_CODE.set(state.exit_code)
        MEMORY_BYTES.set(state.memory_bytes)
        MEMORY_LIMIT_BYTES.set(state.memory_limit_bytes)
        CPU_RATIO.set(round(state.cpu_ratio, 4))
        return state
