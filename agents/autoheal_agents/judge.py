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
