#!/usr/bin/env python3
import asyncio
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from autoheal_agents.fallback import rule_diagnosis
from autoheal_agents.llm.groq_client import AllModelsFailed, GroqClient, diagnose
from backend.app.config import Config
from backend.app.schemas import Incident, Signal

MODELS = ["first-model", "second-model", "third-model"]
GOOD = {
    "severity": "HIGH", "root_cause": "Pods are unavailable.", "recommended_action": "Restart the workload.",
    "action_type": "restart_service", "action_params": {}, "confidence_score": 0.92,
}


def reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


async def main():
    calls = []

    def failover(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == MODELS[0]:
            return httpx.Response(429, headers={"retry-after": "60"})
        if model == MODELS[1]:
            return reply("invalid JSON")
        return reply("<think>internal</think>" + json.dumps(GOOD))

    async with httpx.AsyncClient(transport=httpx.MockTransport(failover)) as http:
        client = GroqClient(http, "fixture-only", MODELS)
        result = await diagnose("test", {}, [], {}, "", client=client)
        assert calls == MODELS
        assert result.model_used == MODELS[2]
        assert [item.error for item in result.attempts] == ["HTTP 429", "JSONDecodeError", None]
        assert client.cooldown[MODELS[0]] > 0
        print("PASS  429 and invalid JSON fail over to the third configured model")

    def unavailable(_request):
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as http:
        client = GroqClient(http, "fixture-only", MODELS)
        incident = Incident(app="test", namespace="sandbox", severity="HIGH",
                            signal=Signal(type="metric_threshold", rule_id="not_ready", matched="0/2 available"))
        try:
            await diagnose("test", {}, [], {}, "", client=client)
        except AllModelsFailed as exc:
            fallback = rule_diagnosis(Config(), incident, exc.attempts)
            assert fallback.source == "rule_fallback" and fallback.action_type == "restart_service"
            assert len(fallback.attempts) == 3
            print("PASS  AllModelsFailed routes to the deterministic readiness playbook")
        else:
            raise AssertionError("Expected AllModelsFailed")


if __name__ == "__main__":
    asyncio.run(main())
