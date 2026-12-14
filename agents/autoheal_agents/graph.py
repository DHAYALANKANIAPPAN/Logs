import asyncio
import logging

import httpx

from backend.app.config import Config
from backend.app.guardrails import Gate, validate
from backend.app.observer import Observer
from backend.app.providers.base import Plan, Snapshot
from backend.app.schemas import Incident, Settings, Step, now
from backend.app.store import Store

from .executor import execute
from .fallback import rule_diagnosis
from .hooks import run_hooks
from .judge import policy_verdict
from .redact import redact
from .verifier import verify

logger = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, config: Config, store: Store, observer: Observer, http: httpx.AsyncClient):
        self.config, self.store, self.observer, self.http = config, store, observer, http
        self.provider = observer.provider

    def step(self, item: Incident, message: str, stage: str | None = None, detail: str = "", status="done"):
        self.store.advance(item, Step(step=message, stage=stage, status=status, detail=detail))

    async def snapshot(self, incident: Incident) -> Snapshot | None:
        if incident.kind != "Deployment":
            return None
        try:
            return await self.provider.snapshot(incident)
        except Exception as exc:
            logger.warning("Snapshot unavailable for %s (%s)", incident.id, type(exc).__name__)
            return None

    def policy(self, incident: Incident, snapshot: Snapshot | None) -> Gate:
        assert incident.diagnosis is not None
        return validate(self.config, incident, snapshot, incident.diagnosis.action_type,
                        incident.diagnosis.action_params, self.store.recent_attempts(incident.target))

    async def diagnose(self, item: Incident, settings: Settings):
        item.diagnosis = rule_diagnosis(self.config, item)

    async def judge(self, item: Incident, settings: Settings, gate: Gate) -> Plan | None:
        item.judge = policy_verdict(gate)
        return gate.plan

    async def finish(self, item: Incident, plan: Plan | None, snapshot: Snapshot | None,
                     resolution: str, reason: str, verified: bool = False):
        item.verified = verified
        await run_hooks(self.config, self.store, self.http, item, "post_heal", plan, snapshot,
                        failure=None if verified else reason)
        status = "resolved" if verified else "escalated"
        self.store.finish(item, status, resolution, reason)

    async def run(self, item: Incident, settings: Settings):
        plan = None
        snapshot = None
        try:
            await self.observer.evidence_for(item)
            self.step(item, "Correlated telemetry")
            while item.action_attempts < self.config.policy.max_attempts_per_incident:
                if item.action_attempts:
                    history = self.store.recent_attempts(item.target)
                    if history:
                        delay = self.config.policy.cooldown_seconds - (now().timestamp() - history[0])
                        if delay > 0:
                            self.step(item, "Waiting for workload cooldown", detail=f"{delay:.0f}s before retry.")
                            await asyncio.sleep(delay + 0.1)
                snapshot = await self.snapshot(item)
                if snapshot and item.evidence.rollout is None:
                    item.evidence.rollout = snapshot.rollout()
                item.status = "diagnosing"
                self.step(item, "Diagnosing incident", status="running")
                if item.diagnosis is None or item.action_attempts:
                    await self.diagnose(item, settings)
                assert item.diagnosis is not None
                self.step(item, "Diagnosis recorded", stage="diagnosed", detail=item.diagnosis.root_cause)
                gate = self.policy(item, snapshot)
                item.status = "judging"
                self.step(item, "Checking action policy")
                plan = await self.judge(item, settings, gate)
                assert item.judge is not None
                self.step(item, f"Judge verdict: {item.judge.verdict.lower()}", stage="judged", detail=item.judge.reasoning)
                if plan is None or plan.action == "escalate_to_dev":
                    await self.finish(item, plan, snapshot, "escalated",
                                      item.judge.reasoning if plan is None else item.diagnosis.root_cause)
                    return
                if settings.require_approval and not item.approved:
                    item.status = "awaiting_approval"
                    self.step(item, "Waiting for operator approval", stage="judged", status="pending")
                    return
                if not settings.autoheal_enabled:
                    await self.finish(item, plan, snapshot, "autoheal_disabled", "Auto-heal was switched off before execution.")
                    return
                item.status = "healing"
                self.step(item, "Running pre-heal hooks", stage="healing", status="running")
                audited = await run_hooks(self.config, self.store, self.http, item, "pre_heal", plan, snapshot)
                if not audited:
                    await self.finish(item, plan, snapshot, "audit_unavailable", "The pre-heal audit write failed.")
                    return
                if settings.dry_run:
                    detail = await execute(self.provider, item, plan, dry_run=True)
                    self.step(item, "Recorded dry run", detail=detail)
                    await self.finish(item, plan, snapshot, "dry_run", "Dry run recorded without a workload change.")
                    return
                self.store.reserve(item)
                item.executed_action = plan.action
                self.store.save(item)
                output = await execute(self.provider, item, plan, dry_run=False)
                item.healed_at = now()
                self.step(item, "Applied typed action", detail=redact(output))
                item.status = "verifying"
                self.step(item, "Waiting for fresh telemetry", stage="verifying", status="running")
                await asyncio.sleep(self.config.policy.verify_delay_seconds)
                assert snapshot is not None
                item.verification = await verify(self.observer, item, snapshot)
                failed = [check.name for check in item.verification.checks if not check.passed]
                if not failed:
                    await self.finish(item, plan, snapshot, "healed", "All post-heal checks passed.", verified=True)
                    return
                reason = "Verification failed: " + ", ".join(failed)
                self.step(item, "Verification failed", detail=reason, status="failed")
                item.evidence.metrics["verification_failure"] = reason
            await self.finish(item, plan, snapshot, "verification_failed", reason)
        except Exception as exc:
            logger.exception("Incident processing failed for %s", item.id)
            detail = redact(str(exc))[:350] or type(exc).__name__
            await self.finish(item, plan, snapshot, "pipeline_failure", detail)
