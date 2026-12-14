from backend.app.config import Config
from backend.app.schemas import Action, Diagnosis, Incident, ModelAttempt


def playbook_action(config: Config, incident: Incident) -> Action:
    playbook = config.playbooks.get(incident.signal.rule_id)
    if playbook is None:
        return "escalate_to_dev"
    if playbook.alternate is not None:
        context = incident.evidence.rollout
        if not context or not context.previous_image or context.age_seconds > (playbook.rollout_window_seconds or 0):
            return playbook.alternate
    return playbook.action


def rule_diagnosis(config: Config, incident: Incident, attempts: list[ModelAttempt] | None = None) -> Diagnosis:
    rule = config.playbooks.get(incident.signal.rule_id)
    action = playbook_action(config, incident)
    return Diagnosis(
        severity=incident.severity, action_type=action, confidence_score=0.85, source="rule_fallback",
        root_cause=rule.root_cause.format(matched=incident.signal.matched) if rule else incident.signal.matched,
        recommended_action=("Restart the deployment and recheck readiness." if action == "restart_service" else
                            rule.recommended_action if rule else "Inspect the incident evidence."),
        attempts=attempts or [],
    )
