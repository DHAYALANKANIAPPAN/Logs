from backend.app.guardrails import Gate
from backend.app.schemas import Judge


def policy_verdict(gate: Gate, fallback_reason: str | None = None) -> Judge:
    return Judge(
        verdict="APPROVE" if gate.plan else "REJECT", score=1.0 if gate.plan else 0.0,
        blast_radius="LOW" if gate.plan else "HIGH", source="policy_fallback",
        reasoning=gate.reason or (
            "The playbook calls for escalation without a workload mutation." if gate.plan.action == "escalate_to_dev"
            else "The typed plan matches the signal playbook and passed the workload, resource and rate limits."
        ),
        policy_note=fallback_reason,
    )


def enforce_verdict(config, incident, snapshot, gate, proposed, history):
    from backend.app.guardrails import memory_bytes, validate
    from backend.app.providers.base import Plan
    from backend.app.schemas import ActionParams

    if gate.plan is None:
        proposed.policy_note = gate.reason
        proposed.verdict = "REJECT"
        return None
    if proposed.verdict == "REJECT":
        return None
    if proposed.score < 0.7 or incident.diagnosis.confidence_score < 0.6 or proposed.blast_radius == "HIGH":
        proposed.policy_note = "The score, diagnosis confidence or blast radius failed deterministic policy."
        proposed.verdict = "REJECT"
        return None
    if proposed.verdict == "APPROVE":
        return gate.plan
    action = proposed.modified_action_type or gate.plan.action
    if action == "escalate_to_dev" and action in config.policy.allowed_actions:
        return Plan(action)
    params = proposed.modified_params or ActionParams()
    check = validate(config, incident, snapshot, action, params, history)
    plan = check.plan
    if plan and (
        plan == gate.plan or (
            plan.action == gate.plan.action == "increase_memory_limit"
            and plan.memory_limit and gate.plan.memory_limit
            and memory_bytes(plan.memory_limit) <= memory_bytes(gate.plan.memory_limit)
        )
    ):
        return plan
    proposed.policy_note = check.reason or "Judge modification would widen or change the deterministic plan."
    proposed.verdict = "REJECT"
    return None
