from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

import httpx

from ..config import Config
from ..schemas import Incident, validate_safe_id
from ..store import Store
from .base import Plan, Snapshot


class RemoteAgentRemediator:
    """Remediator for docker and vm workloads via the outbound agent action queue."""

    def __init__(
        self,
        config: Config,
        store: Store,
        http: httpx.AsyncClient,
        action_events: dict[str, asyncio.Event],
        action_done_events: dict[str, asyncio.Event],
    ):
        self.config = config
        self.store = store
        self.http = http
        self.action_events = action_events
        self.action_done_events = action_done_events

    async def _prom_scalar(self, query: str) -> float | None:
        resp = await self.http.get(f"{self.config.prometheus}/api/v1/query", params={"query": query}, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "success":
            return None
        results = data["data"]["result"]
        if not results:
            return None
        return float(results[0]["value"][1])

    async def snapshot(self, incident: Incident) -> Snapshot:
        tid = validate_safe_id(incident.tenant_id, "tenant_id")
        app = validate_safe_id(incident.app, "app")
        up_val, limit_val, restarts_val = await asyncio.gather(
            self._prom_scalar(f'last_over_time(autoheal_target_up{{tenant_id="{tid}",app="{app}"}}[2m])'),
            self._prom_scalar(f'last_over_time(autoheal_target_memory_limit_bytes{{tenant_id="{tid}",app="{app}"}}[2m])'),
            self._prom_scalar(f'last_over_time(autoheal_target_restarts_total{{tenant_id="{tid}",app="{app}"}}[2m])'),
        )
        if up_val is None and limit_val is None and restarts_val is None:
            raise ValueError("Target metrics unavailable from Prometheus")
        containers: dict[str, dict[str, Any]] = {}
        if limit_val is not None and limit_val > 0:
            limit_mib = max(1, int(limit_val // (1024**2)))
            containers["app"] = {"resources": {"limits": {"memory": f"{limit_mib}Mi"}}}
        else:
            containers["app"] = {"resources": {"limits": {}}}
        restarts = {"app": int(restarts_val or 0)}
        return Snapshot(
            desired=1,
            available=1 if (up_val or 0) >= 1 else 0,
            containers=containers,
            restarts=restarts,
            pods={app},
        )

    async def apply(self, incident: Incident, plan: Plan, dry_run: bool = False) -> str:
        if plan.action == "escalate_to_dev":
            return "Escalated to the workload owner."
        params: dict[str, Any] = {}
        if plan.memory_limit:
            params["memory_limit"] = plan.memory_limit
        if plan.replicas is not None:
            params["replicas"] = plan.replicas
        if dry_run:
            return f"Dry run: agent action {plan.action} on {incident.app} ({params})"

        timeout = self.config.agent_action_timeout
        action_id = self.store.create_action(
            incident.tenant_id,
            incident.target_key,
            incident.id,
            plan.action,
            params,
            ttl_seconds=timeout,
        )
        done = self.action_done_events[action_id]
        done.clear()
        self.action_events[incident.target_key].set()

        with suppress(TimeoutError):
            await asyncio.wait_for(done.wait(), timeout=timeout)
        self.action_done_events.pop(action_id, None)

        self.store.expire_stale_actions()
        record = self.store.get_action(action_id)
        if record is None:
            raise RuntimeError("Queued agent action disappeared.")
        status = record["status"]
        detail = (record.get("result") or {}).get("detail", "")
        if status == "ok":
            return detail or f"Agent executed {plan.action}"
        raise RuntimeError(detail or f"Agent action {plan.action} ended with status={status}")
