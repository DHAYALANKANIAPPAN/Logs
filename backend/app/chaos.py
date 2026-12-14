import asyncio
import contextlib
import json
from pathlib import Path
from typing import Literal

import httpx
import yaml
from pydantic import BaseModel, Field

from .config import ROOT, Config, read_yaml
from .providers.k8s import kubectl, require_name
from .schemas import ScenarioView

PROXY = "http://127.0.0.1:8001/api/v1/namespaces"
CHAOS_ROOT = ROOT / "infra/k8s/chaos"
MANAGED = "app.kubernetes.io/managed-by"


class Baseline(BaseModel):
    namespace: str
    deployment: str
    service: str
    port_name: str
    container_port: int = Field(ge=1, le=65535)

    @property
    def target(self) -> str:
        return f"{self.namespace}/{self.deployment}"


class Inject(BaseModel):
    operation: Literal["bad_release", "readiness", "manifest", "bad_image", "http_spike"]
    image: str | None = None
    manifest: str | None = None
    rate: int = Field(default=20, ge=1, le=20)
    duration_seconds: int = Field(default=60, ge=1, le=60)


class Scenario(ScenarioView):
    inject: list[Inject]


class Chaos:
    def __init__(self, config: Config, http: httpx.AsyncClient):
        data = read_yaml("chaos_scenarios.yaml")
        self.baseline = Baseline.model_validate(data["baseline"])
        for name in (self.baseline.namespace, self.baseline.deployment, self.baseline.service, self.baseline.port_name):
            require_name(name)
        self.scenarios = {item.id: item for value in data["scenarios"] if (item := Scenario.model_validate(value))}
        self.http = http
        self.baseline_file = config.data_dir / "demo-baseline.json"
        self.active: set[str] = set()
        self.tasks: set[asyncio.Task] = set()
        self.installed_manifests: dict[str, Path] = {}
        for scenario in self.scenarios.values():
            for step in scenario.inject:
                if step.operation == "manifest":
                    self.installed_manifests[scenario.target] = self.manifest(step, scenario.target)

    @property
    def targets(self) -> set[str]:
        return {item.target for item in self.scenarios.values()}

    def views(self) -> list[ScenarioView]:
        return [ScenarioView.model_validate({**item.model_dump(exclude={"inject"}), "active": item.id in self.active})
                for item in self.scenarios.values()]

    async def deployment(self) -> dict:
        return json.loads(await kubectl("-n", self.baseline.namespace, "get", "deployment", self.baseline.deployment, "-o", "json"))

    async def save_baseline(self) -> dict:
        obj = await self.deployment()
        if self.baseline_file.exists():
            saved = json.loads(self.baseline_file.read_text(encoding="utf-8"))
            if saved["uid"] == obj["metadata"]["uid"]:
                return saved
            if self.active:
                raise ValueError("The demo deployment was replaced while a scenario was active.")
        replicas = obj["spec"].get("replicas", 1)
        if obj["status"].get("availableReplicas", 0) < replicas:
            raise ValueError("Wait for a healthy demo deployment before capturing its baseline.")
        baseline = {"replicas": replicas, "template": obj["spec"]["template"], "uid": obj["metadata"]["uid"]}
        self.baseline_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.baseline_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(baseline), encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(self.baseline_file)
        return baseline

    async def patch(self, changes: list[dict]):
        return await kubectl("-n", self.baseline.namespace, "patch", f"deployment/{self.baseline.deployment}",
                             "--type=json", "--patch", json.dumps(changes))

    async def readiness(self, enabled: bool) -> int:
        deployment = await self.deployment()
        labels = deployment["spec"]["selector"]["matchLabels"]
        selector = ",".join(f"{key}={value}" for key, value in labels.items())
        result = await kubectl("-n", self.baseline.namespace, "get", "pods", "-l", selector, "-o", "json")
        pods = [item["metadata"]["name"] for item in json.loads(result)["items"]
                if not item["metadata"].get("deletionTimestamp") and item["status"].get("phase") == "Running"]
        path = "enable" if enabled else "disable"
        for name in pods:
            pod = require_name(name)
            url = f"{PROXY}/{self.baseline.namespace}/pods/{pod}:{self.baseline.container_port}/proxy/readyz/{path}"
            response = await self.http.post(url)
            response.raise_for_status()
        return len(pods)

    @staticmethod
    def manifest(step: Inject, target: str) -> Path:
        if not step.manifest:
            raise ValueError("Missing demo manifest")
        path = (CHAOS_ROOT / step.manifest).resolve()
        if path.parent != CHAOS_ROOT or path.suffix != ".yaml":
            raise ValueError("Scenario manifest is outside the demo directory")
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        meta = document["metadata"]
        if document["kind"] != "Deployment" or f"{meta['namespace']}/{meta['name']}" != target:
            raise ValueError("Scenario manifest target does not match configuration")
        if meta.get("labels", {}).get(MANAGED) != "autoheal-chaos":
            raise ValueError("Scenario manifest must identify its managed workload")
        return path

    async def ensure_managed(self, namespace: str, name: str) -> bool:
        raw = await kubectl("-n", require_name(namespace), "get", "deployment", require_name(name),
                            "--ignore-not-found", "-o", "json")
        if raw and json.loads(raw)["metadata"].get("labels", {}).get(MANAGED) != "autoheal-chaos":
            raise ValueError(f"Refusing to change existing unmanaged workload {namespace}/{name}.")
        return bool(raw)

    async def spike(self, rate: int, duration_seconds: int):
        url = f"{PROXY}/{self.baseline.namespace}/services/{self.baseline.service}:{self.baseline.port_name}/proxy/status/500"
        loop = asyncio.get_running_loop()
        for _ in range(duration_seconds):
            ts = loop.time()
            await asyncio.gather(*(self.http.get(url, timeout=2) for _ in range(rate)), return_exceptions=True)
            await asyncio.sleep(max(0, 1 - (loop.time() - ts)))

    async def trigger(self, scenario: Scenario):
        if self.active:
            raise ValueError("Reset the demo before triggering another scenario.")
        baseline = await self.save_baseline()
        if scenario.target == self.baseline.target:
            live = await self.deployment()
            desired = live["spec"].get("replicas", 1)
            if live["status"].get("availableReplicas", 0) < desired or live["spec"]["template"] != baseline["template"]:
                raise ValueError("Reset the demo to restore Podinfo before triggering another scenario.")
        self.active.add(scenario.id)
        for step in scenario.inject:
            match step.operation:
                case "bad_release" | "bad_image":
                    current = await self.deployment()
                    base = "/spec/template/spec/containers/0"
                    changes = [{"op": "add", "path": base + "/image", "value": step.image}]
                    if step.operation == "bad_release":
                        changes.extend([
                            {"op": "add", "path": base + "/command", "value": ["sh", "-c"]},
                            {"op": "add", "path": base + "/args", "value": ["echo 'FATAL: invalid configuration: missing DATABASE_URL' >&2; exit 1"]},
                        ])
                    changes.insert(0, {"op": "test", "path": "/metadata/resourceVersion",
                                       "value": current["metadata"]["resourceVersion"]})
                    await self.patch(changes)
                case "readiness":
                    if not await self.readiness(enabled=False):
                        raise ValueError("No running demo pods accepted the readiness fault.")
                case "manifest":
                    namespace, name = scenario.target.split("/", 1)
                    await self.ensure_managed(namespace, name)
                    await kubectl("apply", "-f", str(self.installed_manifests[scenario.target]))
                case "http_spike":
                    task = asyncio.create_task(self.spike(step.rate, step.duration_seconds))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)

    async def stop(self):
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def reset(self):
        await self.stop()
        baseline = await self.save_baseline()
        live = await self.deployment()
        if live["metadata"]["uid"] != baseline["uid"]:
            raise ValueError("The demo deployment was replaced. Bring up a clean demo before capturing its baseline.")
        for target, path in self.installed_manifests.items():
            if await self.ensure_managed(*target.split("/", 1)):
                await kubectl("delete", "-f", str(path), "--ignore-not-found", "--timeout=25s",
                              "--request-timeout=30s", timeout=32)
        spec = live["spec"]
        if spec["template"] != baseline["template"] or spec.get("replicas", 1) != baseline["replicas"]:
            await self.patch([
                {"op": "replace", "path": "/spec/template", "value": baseline["template"]},
                {"op": "add", "path": "/spec/replicas", "value": baseline["replicas"]},
            ])
        else:
            await self.readiness(enabled=True)
        await kubectl("-n", self.baseline.namespace, "rollout", "status",
                      f"deployment/{self.baseline.deployment}", "--timeout=70s", "--request-timeout=75s", timeout=78)
        self.active.clear()
