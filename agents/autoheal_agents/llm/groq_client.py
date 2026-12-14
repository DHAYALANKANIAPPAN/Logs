import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Generic, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from backend.app.config import Config
from backend.app.schemas import HealthState, ModelAttempt, ProposedDiagnosis

from .prompts import DIAGNOSE, messages

BASE = "https://api.groq.com/openai/v1"
THINK = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
Result = TypeVar("Result", bound=BaseModel)


@dataclass
class ModelResponse(Generic[Result]):
    value: Result
    model_used: str
    attempts: list[ModelAttempt]
    latency_ms: int


class AllModelsFailed(RuntimeError):
    def __init__(self, attempts: list[ModelAttempt], message: str = "All configured models failed"):
        super().__init__(message)
        self.attempts = attempts


def retry_seconds(raw: str | None) -> float:
    if raw:
        try:
            numeric = float(raw)
            if 0 <= numeric < float("inf"):
                return numeric
        except ValueError:
            pass
        try:
            deadline = parsedate_to_datetime(raw)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            return max(0.0, (deadline - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return 60.0


class GroqClient:
    def __init__(self, http: httpx.AsyncClient, api_key: str, models: list[str]):
        self.http, self.api_key = http, api_key
        self.models = list(dict.fromkeys(models))
        self.cooldown: dict[str, float] = {}
        self.state: HealthState = "checking" if api_key else "unconfigured"
        self.auth_error: str | None = None

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    async def initialize(self) -> list[str]:
        if not self.api_key:
            return []
        try:
            response = await self.http.get(BASE + "/models", headers=self.headers, timeout=10)
            if response.status_code in {401, 403}:
                self.auth_error = f"HTTP {response.status_code}"
            response.raise_for_status()
            supported = {item["id"] for item in response.json()["data"]}
            dropped = [model for model in self.models if model not in supported]
            self.models = [model for model in self.models if model in supported]
            self.state = "ok" if self.models else "unreachable"
            return dropped
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            self.state = "unreachable"
            return []

    async def complete(self, schema: type[Result], prompt: list[dict[str, str]], *,
                       avoid_first: str | None = None) -> ModelResponse[Result]:
        started = monotonic()
        attempts: list[ModelAttempt] = []
        if not self.api_key:
            raise AllModelsFailed(attempts, "Groq key is missing")
        if self.auth_error:
            model = self.models[0] if self.models else "model discovery"
            raise AllModelsFailed([ModelAttempt(model=model, error=self.auth_error)], "Groq authentication failed")
        order = list(self.models)
        if avoid_first and len(order) > 1 and order[0] == avoid_first:
            order = order[1:] + order[:1]
        for model in order:
            if self.cooldown.get(model, 0) > monotonic():
                attempts.append(ModelAttempt(model=model, error="Rate-limit cooldown"))
                continue
            try:
                response = await self.http.post(BASE + "/chat/completions", headers=self.headers, timeout=10, json={
                    "model": model, "temperature": 0.1, "response_format": {"type": "json_object"}, "messages": prompt,
                })
                if response.status_code == 429:
                    self.cooldown[model] = monotonic() + retry_seconds(response.headers.get("Retry-After"))
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise ValueError("Model reply content is not text")
                value = schema.model_validate(json.loads(THINK.sub("", content).strip()))
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                error = f"HTTP {status}"
                attempts.append(ModelAttempt(model=model, error=error))
                if status in {401, 403}:
                    self.auth_error = error
                    break
            except (httpx.RequestError, ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
                attempts.append(ModelAttempt(model=model, error=type(exc).__name__))
            else:
                attempts.append(ModelAttempt(model=model))
                self.state = "ok"
                return ModelResponse(value, model, attempts, round((monotonic() - started) * 1000))
        self.state = "unreachable"
        raise AllModelsFailed(attempts)


async def diagnose(service_name: str, metrics: dict, logs: list[str], evidence: dict, api_key: str,
                   *, client: GroqClient | None = None) -> ModelResponse[ProposedDiagnosis]:
    if client is None:
        async with httpx.AsyncClient(timeout=10) as http:
            configured = GroqClient(http, api_key, Config().groq_models)
            await configured.initialize()
            return await diagnose(service_name, metrics, logs, evidence, api_key, client=configured)
    payload = {"service": service_name, "metrics": metrics, **evidence}
    return await client.complete(ProposedDiagnosis, messages(DIAGNOSE, ProposedDiagnosis.model_json_schema(), payload, logs))
