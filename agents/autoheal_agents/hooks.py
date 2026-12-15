import json
import os
from dataclasses import asdict

import httpx

from backend.app.config import Config
from backend.app.providers.base import Plan, Snapshot
from backend.app.schemas import HookResult, Incident, Phase, now
from backend.app.store import Store


def append_record(config: Config, filename: str, record: dict):
    config.data_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(config.data_dir / filename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as target:
        target.write(json.dumps(record, default=str) + "\n")
        target.flush()
        os.fsync(target.fileno())


async def run_hooks(
    config: Config,
    store: Store,
    http: httpx.AsyncClient,
    item: Incident,
    phase: Phase,
    plan: Plan | None,
    snapshot: Snapshot | None,
    failure: str | None = None,
    webhook_url: str | None = None,
) -> bool:
    names = config.policy.pre_heal if phase == "pre_heal" else config.policy.post_heal
    audited = phase == "post_heal"
    target_webhook = (webhook_url or config.alert_webhook or "").strip()
    for name in names:
        event = HookResult(phase=phase, name=name, status="done")
        record = {
            "ts": now().isoformat(),
            "tenant_id": item.tenant_id,
            "incident_id": item.id,
            "workload": item.target_key,
            "env_type": item.env_type,
            "phase": phase,
            "action": asdict(plan) if plan else None,
            "verified": item.verified,
            "failure": failure,
            "attempt": item.action_attempts,
        }
        try:
            if name == "audit_log":
                append_record(config, "audit.jsonl", record)
                audited = True
                event.detail = "Recorded the action and incident state."
            elif name == "snapshot_state":
                if snapshot is None:
                    raise ValueError("Workload snapshot unavailable")
                resources = {key: value.get("resources", {}) for key, value in snapshot.containers.items()}
                append_record(config, "snapshots.jsonl", {
                    **record,
                    "revision": snapshot.revision,
                    "image": snapshot.current_image,
                    "replicas": snapshot.desired,
                    "resources": resources,
                })
                event.detail = f"Saved revision {snapshot.revision}, image, replica count and resource limits."
            elif name == "notify_webhook":
                if target_webhook:
                    response = await http.post(target_webhook, json=record, timeout=4)
                    response.raise_for_status()
                    event.detail = f"Webhook accepted the event ({response.status_code})."
                else:
                    event.status, event.detail = "skipped", "No alert webhook configured."
            elif name == "escalation":
                event.status, event.detail = ("done", failure) if failure else ("skipped", "No escalation needed.")
        except Exception as exc:
            event.status = "failed"
            event.detail = f"{name.replace('_', ' ').capitalize()} failed ({type(exc).__name__})."
        item.hooks.append(event)
        store.save(item)
    return audited
