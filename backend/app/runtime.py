import asyncio
import logging
from collections import defaultdict
from contextlib import AsyncExitStack, suppress

import httpx

from autoheal_agents.graph import Pipeline

from .chaos import Chaos
from .config import Config
from .observer import Observer
from .providers.k8s import K8sProvider, kubectl
from .schemas import TERMINAL, App, Health, Incident, SettingsPatch, Stats, Step, now
from .store import Store

logger = logging.getLogger(__name__)


class Runtime:
    def __init__(self, config: Config, http: httpx.AsyncClient):
        self.config = config
        self.http = http
        self.store = Store(config.data_dir / "autoheal.db")
        self.settings = config.settings
        self.provider = K8sProvider(config, http)
        self.observer = Observer(config, self.provider)
        self.pipeline = Pipeline(config, self.store, self.observer, http)
        self.chaos = Chaos(config, http)
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.scheduled: set[str] = set()
        self.workload_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.chaos_lock = asyncio.Lock()
        self.blocked: set[str] = set()
        self.quiet_until: dict[str, float] = {}
        self.tasks: list[asyncio.Task] = []

    async def start(self):
        self.store.reconcile_startup()
        self.tasks = [asyncio.create_task(self.observe_loop()), *(asyncio.create_task(self.worker()) for _ in range(2))]
        self.tasks.append(asyncio.create_task(self.initialize_telemetry()))
        if self.settings.llm_enabled:
            self.tasks.append(asyncio.create_task(self.pipeline.initialize_groq()))

    async def initialize_telemetry(self):
        try:
            await self.provider.init_labels()
        except Exception as exc:
            logger.warning("Loki label discovery unavailable (%s)", type(exc).__name__)

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with suppress(asyncio.CancelledError):
                await task
        await self.chaos.stop()
        self.store.close()

    def schedule(self, item: Incident):
        if item.id not in self.scheduled:
            self.scheduled.add(item.id)
            self.queue.put_nowait(item.id)

    async def observe_loop(self):
        while True:
            try:
                await self.observe()
            except Exception as exc:
                logger.warning("Observer will retry (%s)", type(exc).__name__)
            await asyncio.sleep(self.observer.detection_interval)

    async def observe(self):
        detections, successful = await self.observer.scan()
        active = self.observer.latest
        self.store.release_cleared(active, successful)
        open_workloads: set[str] = set()
        for item in self.store.list():
            if item.status in TERMINAL or item.target in self.blocked:
                continue
            key = (item.target, item.signal.rule_id)
            if item.status in {"detected", "awaiting_approval"} and item.signal.rule_id in successful and key not in active:
                self.store.finish(item, "resolved", "self_recovered", "The signal cleared before any workload change.")
                continue
            open_workloads.add(item.target)
            if self.settings.autoheal_enabled and (item.status == "detected" or (item.status == "awaiting_approval" and (item.approved or not self.settings.require_approval))):
                self.schedule(item)

        latched = self.store.seen()
        for found in detections:
            if found.target in self.blocked or found.target in open_workloads or now().timestamp() < self.quiet_until.get(found.target, 0):
                continue
            if found.key in latched:
                continue
            app = self.observer.inventory.apps[found.target]
            if app.namespace in self.config.policy.namespace_denylist:
                continue
            item = Incident(
                app=app.name, namespace=app.namespace, workload_id=app.id, kind=app.kind, pod=found.pod,
                container=found.container, severity=found.severity, signal=found.signal, evidence=found.evidence,
                healing_steps=[Step(step="Incident detected", stage="detected", status="done", detail=found.signal.matched)],
            )
            if self.store.create(item):
                open_workloads.add(item.target)
                if self.settings.autoheal_enabled:
                    self.schedule(item)

    async def worker(self):
        while True:
            item_id = await self.queue.get()
            try:
                item = self.store.get(item_id)
                if item is None:
                    continue
                async with self.workload_locks[item.target]:
                    item = self.store.get(item_id)
                    if item and item.status not in TERMINAL and item.target not in self.blocked and self.settings.autoheal_enabled:
                        await self.pipeline.run(item, self.settings)
            except Exception:
                logger.exception("Worker error for %s", item_id)
            finally:
                self.scheduled.discard(item_id)
                self.queue.task_done()

    async def trigger(self, scenario_id: str, target: str):
        scenario = self.chaos.scenarios.get(scenario_id)
        if scenario is None or scenario.target != target:
            raise ValueError("Select a configured scenario and its exact demo target.")
        if target.split("/", 1)[0] in self.config.policy.namespace_denylist:
            raise ValueError("The demo namespace is protected by policy.")
        async with self.chaos_lock, self.workload_locks[target]:
            await self.chaos.trigger(scenario)
            self.observer.refreshed = 0

    async def reset(self):
        async with self.chaos_lock:
            targets = self.chaos.targets
            self.blocked.update(targets)
            try:
                async with AsyncExitStack() as stack:
                    for target in sorted(targets):
                        await stack.enter_async_context(self.workload_locks[target])
                    await self.chaos.reset()
                    self.store.reset_demo(targets)
                    self.observer.first_seen = {key: value for key, value in self.observer.first_seen.items() if key[0] not in targets}
                    self.observer.refreshed = 0
                    self.quiet_until.update(dict.fromkeys(targets, now().timestamp() + 17))
            finally:
                self.blocked.difference_update(targets)

    def approve(self, item: Incident) -> Incident:
        if item.status != "awaiting_approval":
            raise ValueError("Incident is not awaiting approval.")
        item.approved = True
        self.store.advance(item, Step(step="Approved by operator", stage="judged", status="done"))
        if self.settings.autoheal_enabled:
            self.schedule(item)
        return item

    def change_settings(self, patch: SettingsPatch):
        for key, value in patch.model_dump(exclude_none=True).items():
            setattr(self.settings, key, value)
        return self.settings

    def apps(self) -> list[App]:
        incidents: dict[str, Incident] = {}
        latest_open: dict[str, Incident] = {}
        for item in self.store.list():
            incidents.setdefault(item.target, item)
            if item.status not in TERMINAL:
                latest_open.setdefault(item.target, item)
        result = []
        for app in self.observer.inventory.apps.values():
            app = app.model_copy()
            if item := incidents.get(app.id):
                app.last_incident_id = item.id
            if item := latest_open.get(app.id):
                if item.status in {"healing", "verifying"}:
                    app.status = "healing"
                elif item.severity == "CRITICAL":
                    app.status = "critical"
                else:
                    app.status = "degraded"
            result.append(app)
        return sorted(result, key=lambda app: (app.namespace, app.name, app.kind))

    def stats(self) -> Stats:
        apps, items = self.apps(), self.store.list()
        today = now().date()
        resolved = [item for item in items if item.resolved_at and item.resolved_at.date() == today]
        times = [item.time_to_heal_seconds for item in items if item.verified and item.time_to_heal_seconds is not None]
        diagnosed = [item.diagnosis for item in items if item.diagnosis]
        return Stats(
            apps_total=len(apps), apps_healthy=sum(app.status == "healthy" for app in apps),
            open_incidents=sum(item.status not in TERMINAL for item in items),
            resolved_today=sum(item.status == "resolved" and item.resolution != "demo_reset" for item in resolved),
            avg_heal_seconds=round(sum(times) / len(times), 2) if times else 0,
            autoheal_enabled=self.settings.autoheal_enabled,
            ai_diagnosed_pct=round(100 * sum(item.source == "ai" for item in diagnosed) / len(diagnosed), 2) if diagnosed else 0,
            escalated_today=sum(item.status == "escalated" for item in resolved),
        )

    async def health(self) -> Health:
        async def endpoint(url: str):
            response = await self.http.get(url, timeout=3)
            response.raise_for_status()

        checks = await asyncio.gather(
            endpoint(f"{self.config.prometheus}/-/ready"), endpoint(f"{self.config.loki}/ready"),
            kubectl("get", "--raw=/readyz", timeout=5), return_exceptions=True,
        )
        prom, loki, cluster = ("unreachable" if isinstance(item, BaseException) else "ok" for item in checks)
        groq = "disabled" if not self.settings.llm_enabled else self.pipeline.groq.state
        return Health(prometheus=prom, loki=loki, cluster=cluster, groq=groq)
