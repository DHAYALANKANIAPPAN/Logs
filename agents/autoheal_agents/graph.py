import asyncio
import logging

import httpx
from langgraph.graph import END, START, StateGraph

from backend.app.config import Config
from backend.app.guardrails import Gate, validate
from backend.app.observer import Observer
from backend.app.providers.base import Snapshot
from backend.app.schemas import (
    CAPABILITIES,
    ActionParams,
    Diagnosis,
    Incident,
    Judge,
    ProposedVerdict,
    Settings,
    Step,
    now,
)
from backend.app.store import Store

from .executor import execute
from .fallback import playbook_action, rule_diagnosis
from .hooks import run_hooks
from .judge import enforce_verdict, policy_verdict
from .llm.groq_client import AllModelsFailed, GroqClient, diagnose
from .llm.prompts import JUDGE, messages
from .redact import redact
from .state import HealingState
from .verifier import verify

logger = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, config: Config, store: Store, observer: Observer, http: httpx.AsyncClient, executors=None):
        self.config, self.store, self.observer, self.http = config, store, observer, http
        self.provider = observer.provider
        self.executors = executors or {}
        self.groq = GroqClient(http, config.groq_key, config.groq_models)
        self.model_lock = asyncio.Lock()
        graph = StateGraph(HealingState)
        graph.add_node("observe", self.observe)
        graph.add_node("diagnose", self.diagnose)
        graph.add_node("guardrail_check", self.guardrail_check)
        graph.add_node("judge", self.judge)
        graph.add_node("approval", self.approval)
        graph.add_node("pre_hooks", self.pre_hooks)
        graph.add_node("execute", self.execute)
        graph.add_node("wait", self.wait)
        graph.add_node("verify", self.verify)
        graph.add_node("retry", self.retry)
        graph.add_node("post_hooks", self.post_hooks)
        graph.add_edge(START, "observe")
        graph.add_edge("observe", "diagnose")
        graph.add_edge("diagnose", "guardrail_check")
        graph.add_edge("guardrail_check", "judge")
        graph.add_conditional_edges("judge", self.after_judge, ["approval", "pre_hooks", "post_hooks"])
        graph.add_edge("approval", END)
        graph.add_conditional_edges("pre_hooks", lambda state: "post_hooks" if state.reason else "execute",
                                    ["post_hooks", "execute"])
        graph.add_conditional_edges("execute", lambda state: "post_hooks" if state.reason else "wait",
                                    ["post_hooks", "wait"])
        graph.add_edge("wait", "verify")
        graph.add_conditional_edges("verify", self.after_verify, ["post_hooks", "retry"])
        graph.add_conditional_edges("retry", lambda state: "post_hooks" if state.verified else "diagnose",
                                    ["post_hooks", "diagnose"])
        graph.add_edge("post_hooks", END)
        self.graph = graph.compile()

    def _remediator(self, incident: Incident):
        if incident.executor in self.executors:
            return self.executors[incident.executor]
        return self.provider

    async def initialize_groq(self):
        async with self.model_lock:
            if self.groq.state == "checking":
                for model in await self.groq.initialize():
                    logger.info("Configured Groq model unavailable: %s", model)

    def step(self, item: Incident, message: str, stage: str | None = None, detail: str = "", status="done"):
        self.store.advance(item, Step(step=message, stage=stage, status=status, detail=detail))

    async def snapshot(self, incident: Incident) -> Snapshot | None:
        if incident.env_type == "kubernetes" and incident.kind != "Deployment":
            return None
        try:
            return await self._remediator(incident).snapshot(incident)
        except Exception as exc:
            logger.warning("Snapshot unavailable for %s (%s)", incident.id, type(exc).__name__)
            return None

    async def observe(self, state: HealingState):
        item = state.incident
        await self.observer.evidence_for(item)
        snapshot = await self.snapshot(item)
        if snapshot and item.evidence.rollout is None:
            item.evidence.rollout = snapshot.rollout()
        self.step(item, "Correlated telemetry")
        return {"incident": item, "snapshot": snapshot}

    async def diagnose(self, state: HealingState):
        item = state.incident
        item.status = "diagnosing"
        self.step(item, "Diagnosing incident", status="running")
        if item.recurrence >= 2:
            item.diagnosis = Diagnosis(
                severity=item.severity,
                root_cause=f"Recurring incident ({item.recurrence} occurrences in 1h), likely a code defect.",
                recommended_action="Escalate to the workload owner instead of repeating automated changes.",
                action_type="escalate_to_dev",
                confidence_score=1.0,
                source="rule_fallback",
            )
            self.step(item, "Diagnosis recorded", "diagnosed", item.diagnosis.root_cause)
            return {"incident": item}
        if item.diagnosis is None:
            if state.settings.llm_enabled:
                await self.initialize_groq()
                evidence = item.evidence.model_dump(exclude={"metrics", "logs"})
                evidence["rule"] = item.signal.model_dump()
                evidence["env_type"] = item.env_type
                evidence["supported_actions"] = list(item.supported_actions or CAPABILITIES[item.env_type])
                evidence["trusted_playbook_action"] = playbook_action(self.config, item)
                try:
                    result = await diagnose(
                        item.target_key, item.evidence.metrics, item.evidence.logs, evidence,
                        self.config.groq_key, client=self.groq,
                    )
                except AllModelsFailed as exc:
                    item.diagnosis = rule_diagnosis(self.config, item, exc.attempts)
                else:
                    output = result.value.model_dump()
                    output["root_cause"] = redact(output["root_cause"])
                    output["recommended_action"] = redact(output["recommended_action"])
                    item.diagnosis = Diagnosis(
                        **output, model_used=result.model_used, attempts=result.attempts,
                        latency_ms=result.latency_ms, source="ai",
                    )
            else:
                item.diagnosis = rule_diagnosis(self.config, item)
        elif item.action_attempts:
            original = item.diagnosis
            item.diagnosis = rule_diagnosis(self.config, item, original.attempts)
        self.step(item, "Diagnosis recorded", "diagnosed", item.diagnosis.root_cause)
        return {"incident": item}

    async def guardrail_check(self, state: HealingState):
        item = state.incident
        assert item.diagnosis is not None
        item.status = "judging"
        history = self.store.recent_attempts(item.tenant_id, item.target_key)
        gate = validate(
            self.config, item, state.snapshot, item.diagnosis.action_type,
            item.diagnosis.action_params, history,
        )
        self.step(item, "Checked deterministic guardrails", detail=gate.reason)
        return {"incident": item, "plan": gate.plan, "reason": gate.reason}

    async def judge(self, state: HealingState):
        item = state.incident
        assert item.diagnosis is not None
        gate = Gate(state.plan, state.reason)
        history = self.store.recent_attempts(item.tenant_id, item.target_key)
        if gate.plan is None:
            item.judge = policy_verdict(gate)
        elif gate.plan.action == "escalate_to_dev" and state.reason:
            item.judge = policy_verdict(gate)
        elif item.judge is None and state.settings.llm_enabled and not item.action_attempts:
            snapshot = state.snapshot
            policy = self.config.policy.model_dump(mode="json")
            policy["last_heal_at"] = history[0] if history else None
            evidence = {
                "signal": item.signal.model_dump(),
                "proposal": item.diagnosis.model_dump(),
                "policy": policy,
                "env_type": item.env_type,
                "supported_actions": list(item.supported_actions or CAPABILITIES[item.env_type]),
                "workload": item.target_key,
                "replicas": snapshot.desired if snapshot else None,
                "memory_limits": {
                    name: value.get("resources", {}).get("limits", {}).get("memory")
                    for name, value in snapshot.containers.items()
                } if snapshot else {},
            }
            try:
                reply = await self.groq.complete(
                    ProposedVerdict,
                    messages(JUDGE, ProposedVerdict.model_json_schema(), evidence, item.evidence.logs),
                    avoid_first=item.diagnosis.model_used or next(iter(self.groq.models), None),
                )
            except AllModelsFailed as exc:
                item.judge = policy_verdict(gate, str(exc))
                item.judge.attempts = exc.attempts
            else:
                verdict = reply.value.model_dump()
                verdict["reasoning"] = redact(verdict["reasoning"])
                item.judge = Judge(
                    **verdict, model_used=reply.model_used, source="ai",
                    attempts=reply.attempts, latency_ms=reply.latency_ms,
                )
        elif item.judge is None or item.action_attempts or item.judge.source == "policy_fallback":
            note = item.judge.policy_note if item.judge else None
            item.judge = policy_verdict(gate, note)
        plan = enforce_verdict(self.config, item, state.snapshot, gate, item.judge, history)
        self.step(item, f"Judge verdict: {item.judge.verdict.lower()}", "judged", item.judge.reasoning)
        if plan is None:
            return {"incident": item, "plan": None, "reason": item.judge.policy_note or item.judge.reasoning}
        if plan.action == "escalate_to_dev":
            reason = state.reason or item.diagnosis.root_cause
            return {"incident": item, "plan": plan, "reason": reason}
        return {"incident": item, "plan": plan}

    @staticmethod
    def after_judge(state: HealingState):
        if state.plan is None or state.reason:
            return "post_hooks"
        if state.settings.require_approval and not state.incident.approved:
            return "approval"
        return "pre_hooks"

    async def approval(self, state: HealingState):
        item = state.incident
        item.status = "awaiting_approval"
        self.step(item, "Waiting for operator approval", "judged", status="pending")
        return {"incident": item}

    async def pre_hooks(self, state: HealingState):
        item = state.incident
        item.status = "healing"
        self.step(item, "Running pre-heal hooks", "healing", status="running")
        audited = await run_hooks(
            self.config, self.store, self.http, item, "pre_heal",
            state.plan, state.snapshot, webhook_url=state.settings.webhook_url,
        )
        if audited:
            return {"incident": item}
        return {"incident": item, "reason": "The pre-heal audit write failed.", "resolution": "audit_unavailable"}

    async def execute(self, state: HealingState):
        item, plan = state.incident, state.plan
        assert plan is not None
        fresh = await self.snapshot(item)
        history = self.store.recent_attempts(item.tenant_id, item.target_key)
        check = validate(
            self.config, item, fresh, plan.action,
            ActionParams(replicas=plan.replicas, memory_limit=plan.memory_limit),
            history,
        )
        if not state.settings.autoheal_enabled or (state.settings.require_approval and not item.approved):
            return {"reason": "Operator settings changed before execution.", "resolution": "settings_changed"}
        if check.plan != plan:
            return {"reason": check.reason or "The workload changed after review.", "resolution": "stale_plan"}
        remediator = self._remediator(item)
        if state.settings.dry_run:
            output = await execute(remediator, item, plan, dry_run=True)
            self.step(item, "Recorded dry run", detail=output)
            return {"incident": item, "reason": "Dry run recorded without a workload change.", "resolution": "dry_run"}
        self.store.reserve(item)
        item.executed_action = plan.action
        item.approved = False
        self.store.save(item)
        try:
            output = await execute(remediator, item, plan, dry_run=False)
        except Exception as exc:
            reason = redact(str(exc))[:350] or type(exc).__name__
            self.step(item, "Action execution failed", detail=reason, status="failed")
            return {"incident": item, "reason": reason, "resolution": "execution_failed"}
        item.healed_at = now()
        self.step(item, "Applied typed action", detail=redact(output))
        return {"incident": item, "snapshot": fresh}

    async def wait(self, state: HealingState):
        item = state.incident
        item.status = "verifying"
        self.step(item, "Waiting for fresh telemetry", "verifying", status="running")
        await asyncio.sleep(self.config.policy.verify_delay_seconds)
        return {"incident": item}

    async def verify(self, state: HealingState):
        item = state.incident
        assert state.snapshot is not None
        item.verification = await verify(self.observer, item, state.snapshot, remediator=self._remediator(item))
        failed = [check.name for check in item.verification.checks if not check.passed]
        if not failed:
            self.step(item, "Verification passed", "verifying", detail="All checks passed.")
            return {"incident": item, "verified": True, "reason": "All post-heal checks passed.", "resolution": "healed"}
        reason = "Verification failed: " + ", ".join(failed)
        self.step(item, "Verification failed", "verifying", reason, status="failed")
        item.evidence.metrics["verification_failure"] = reason
        return {"incident": item, "verified": False, "reason": reason, "resolution": "verification_failed"}

    def after_verify(self, state: HealingState):
        if state.verified or state.incident.action_attempts >= self.config.policy.max_attempts_per_incident:
            return "post_hooks"
        return "retry"

    async def retry(self, state: HealingState):
        item = state.incident
        history = self.store.recent_attempts(item.tenant_id, item.target_key)
        delay = self.config.policy.cooldown_seconds - (now().timestamp() - history[0]) if history else 0
        if delay > 0:
            self.step(item, "Waiting for workload cooldown", detail=f"{delay:.0f}s before retry.")
            await asyncio.sleep(delay + 0.1)
        assert state.snapshot is not None
        item.verification = await verify(self.observer, item, state.snapshot, remediator=self._remediator(item))
        if item.verification.status == "passed":
            self.step(item, "Verification passed", "verifying", detail="Telemetry recovered during the cooldown.")
            return {"incident": item, "verified": True, "reason": "All post-heal checks passed.", "resolution": "healed"}
        item.judge = None
        return {"incident": item, "snapshot": await self.snapshot(item), "reason": "", "resolution": "verification_failed"}

    async def post_hooks(self, state: HealingState):
        item = state.incident
        item.verified = state.verified
        await run_hooks(
            self.config, self.store, self.http, item, "post_heal",
            state.plan, state.snapshot,
            failure=None if state.verified else state.reason,
            webhook_url=state.settings.webhook_url,
        )
        self.store.finish(item, "resolved" if state.verified else "escalated", state.resolution, state.reason)
        return {"incident": item}

    async def run(self, item: Incident, settings: Settings):
        try:
            await self.graph.ainvoke({"incident": item, "settings": settings}, config={"recursion_limit": 40})
        except Exception as exc:
            logger.exception("Incident processing failed for %s", item.id)
            await self.post_hooks(
                HealingState(
                    incident=item, settings=settings, resolution="pipeline_failure",
                    reason=redact(str(exc))[:350] or type(exc).__name__,
                )
            )
