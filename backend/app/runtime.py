import asyncio
import logging
import sqlite3
from collections import defaultdict
from contextlib import suppress
from typing import Any

import httpx

from autoheal_agents.graph import Pipeline
from autoheal_agents.redact import redact

from .auth import RateLimiter, generate_token
from .config import Config
from .onboarding import generate_onboarding
from .providers.k8s import K8sProvider, kubectl
from .providers.remote import RemoteAgentRemediator
from .schemas import (
    CAPABILITIES,
    EXECUTOR_BY_ENV,
    TERMINAL,
    AgentActionMessage,
    AgentActionResult,
    AgentHeartbeat,
    AppRegister,
    AppRegistered,
    AppStatus,
    AppView,
    Health,
    Incident,
    LogEntry,
    Settings,
    SettingsPatch,
    Stats,
    Step,
    TenantCreated,
    TenantView,
    now,
    validate_safe_id,
)
from .store import Store

logger = logging.getLogger(__name__)


class Runtime:
    def __init__(self, config: Config, http: httpx.AsyncClient):
        self.config = config
        self.http = http
        self.store = Store(config.data_dir / "autoheal.db")
        self.default_settings = config.settings
        self.provider = K8sProvider(config, http)
        self.observer = self._make_observer()
        self.action_events: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self.action_done_events: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self.remote_remediator = RemoteAgentRemediator(
            config, self.store, http, self.action_events, self.action_done_events,
        )
        executors = {
            "k8s": self.provider,
            "agent:docker": self.remote_remediator,
            "agent:systemd": self.remote_remediator,
        }
        self.pipeline = Pipeline(config, self.store, self.observer, http, executors=executors)
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.scheduled: set[str] = set()
        self.workload_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.tenant_create_limiter = RateLimiter(max_events=30, window_seconds=60)
        self.auth_fail_limiter = RateLimiter(max_events=30, window_seconds=60)
        self.tasks: list[asyncio.Task] = []

    def _make_observer(self):
        from .observer import Observer
        return Observer(self.config, self.provider)

    async def start(self):
        self.store.reconcile_startup()
        self.tasks = [
            asyncio.create_task(self.observe_loop()),
            *(asyncio.create_task(self.worker()) for _ in range(2)),
            asyncio.create_task(self.initialize_telemetry()),
        ]
        if self.default_settings.llm_enabled:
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

    def _process_app_detections(
        self,
        app: AppView,
        tenant: TenantView,
        detections: list,
        successful: set[str],
        app_active: set[tuple[str, str]],
        k8s_key: str = "",
    ):
        self.store.release_cleared(app.tenant_id, app_active, successful, app_id=app.id)

        open_workloads: set[str] = set()
        for item in self.store.list(app.tenant_id):
            if item.status in TERMINAL:
                continue
            if item.target_key != app.id:
                open_workloads.add(item.target_key)
                continue
            key = (item.target_key, item.signal.rule_id)
            if item.status in {"detected", "awaiting_approval"} and item.signal.rule_id in successful and key not in app_active:
                self.store.finish(item, "resolved", "self_recovered", "The signal cleared before any workload change.")
                continue
            open_workloads.add(item.target_key)
            if tenant.settings.autoheal_enabled and (
                item.status == "detected"
                or (item.status == "awaiting_approval" and (item.approved or not tenant.settings.require_approval))
            ):
                self.schedule(item)

        latched = self.store.seen(app.tenant_id)
        for found in detections:
            if app.id in open_workloads or (app.id, found.signal.rule_id) in latched:
                continue
            prior_heals = self.store.recurrence_count(app.tenant_id, app.id, found.signal.rule_id)
            recurrence = prior_heals + 1
            ns = app.target["namespace"] if app.env_type == "kubernetes" else app.tenant_id
            kind = "Deployment" if app.env_type == "kubernetes" else "Unknown"
            item = Incident(
                tenant_id=app.tenant_id,
                app_id=app.id,
                env_type=app.env_type,
                target=app.target,
                executor=EXECUTOR_BY_ENV[app.env_type],
                supported_actions=list(CAPABILITIES[app.env_type]),
                recurrence=recurrence,
                app=app.name,
                namespace=ns,
                kind=kind,
                workload_id=k8s_key or app.id,
                pod=found.pod,
                container=found.container,
                severity=found.severity,
                signal=found.signal,
                evidence=found.evidence,
                healing_steps=[Step(step="Incident detected", stage="detected", status="done", detail=found.signal.matched)],
            )
            if self.store.create(item):
                open_workloads.add(app.id)
                if tenant.settings.autoheal_enabled:
                    self.schedule(item)

    @staticmethod
    def _derive_app_status(app: AppView, tenant_incidents: list[Incident], base_pods_ready: int, base_pods_total: int) -> tuple[AppStatus, str | None]:
        app_incs = [item for item in tenant_incidents if item.target_key == app.id]
        last_id = app_incs[0].id if app_incs else app.last_incident_id
        latest_open = next((item for item in app_incs if item.status not in TERMINAL), None)
        if app.env_type in {"docker", "vm"} and app.connector.last_seen and (now().timestamp() - app.connector.last_seen.timestamp()) > 60:
            return "connector_offline", last_id
        if latest_open:
            if latest_open.status in {"healing", "verifying"}:
                return "healing", last_id
            if latest_open.severity == "CRITICAL":
                return "critical", last_id
            return "degraded", last_id
        if base_pods_total > 0:
            return ("healthy" if base_pods_ready >= base_pods_total else "degraded"), last_id
        if app.connector.last_seen or app.connector.logs_flowing or app.connector.metrics_flowing:
            return "connected", last_id
        return app.status, last_id

    async def observe(self):
        apps = self.store.list_all_apps()
        if not apps:
            return

        k8s_apps = [app for app in apps if app.env_type == "kubernetes"]
        if k8s_apps:
            detections, successful = await self.observer.scan()
            active = self.observer.latest
            for app in k8s_apps:
                tenant = self.store.get_tenant(app.tenant_id)
                if tenant is None:
                    continue
                k8s_key = f"{app.target['namespace']}/{app.target['workload']}"
                app_detections = [d for d in detections if d.target == k8s_key]
                app_active = {(app.id, rule) for target, rule in active if target == k8s_key}
                self._process_app_detections(app, tenant, app_detections, successful, app_active, k8s_key=k8s_key)

                inv_app = self.observer.inventory.apps.get(k8s_key)
                pods = inv_app.pods if inv_app else app.pods
                metrics = inv_app.metrics if inv_app else app.metrics
                tenant_incs = self.store.list(app.tenant_id)
                status, last_id = self._derive_app_status(app, tenant_incs, pods.ready, pods.total)
                self.store.save_app_state(app.id, status, app.connector, pods, metrics, last_id, app.last_telemetry_at)

        remote_apps = [app for app in apps if app.env_type in {"docker", "vm"}]
        for app in remote_apps:
            tenant = self.store.get_tenant(app.tenant_id)
            if tenant is None:
                continue
            try:
                detections, successful, active_keys, metrics, pods = await self.observer.scan_remote_app(app)
            except Exception as exc:
                logger.warning("Remote scan failed for %s (%s)", app.id, type(exc).__name__)
                continue
            self._process_app_detections(app, tenant, detections, successful, active_keys)
            tenant_incs = self.store.list(app.tenant_id)
            status, last_id = self._derive_app_status(app, tenant_incs, pods.ready, pods.total)
            self.store.save_app_state(app.id, status, app.connector, pods, metrics, last_id, app.last_telemetry_at)

    async def worker(self):
        while True:
            item_id = await self.queue.get()
            try:
                item = self.store.get(item_id)
                if item is None:
                    continue
                lock_key = f"{item.tenant_id}:{item.target_key}"
                async with self.workload_locks[lock_key]:
                    item = self.store.get(item_id)
                    tenant = self.store.get_tenant(item.tenant_id) if item else None
                    if item and tenant and item.status not in TERMINAL and tenant.settings.autoheal_enabled:
                        await self.pipeline.run(item, tenant.settings)
            except Exception:
                logger.exception("Worker error for %s", item_id)
            finally:
                self.scheduled.discard(item_id)
                self.queue.task_done()

    # ---- Tenants ----

    def create_tenant(self, name: str) -> TenantCreated:
        token, token_hash, prefix = generate_token()
        tenant = self.store.create_tenant(name, token_hash, prefix, self.default_settings.model_copy())
        return TenantCreated(tenant=tenant, admin_token=token)

    def change_settings(self, tenant: TenantView, patch: SettingsPatch) -> Settings:
        updated = tenant.settings.model_copy()
        for key, value in patch.model_dump(exclude_none=True).items():
            setattr(updated, key, value)
        self.store.update_tenant_settings(tenant.id, updated)
        return updated

    # ---- Apps & Onboarding ----

    def _build_onboarding(self, app: AppView, token: str):
        return generate_onboarding(self.config, app, token)

    async def register_app(self, tenant: TenantView, req: AppRegister) -> AppRegistered:
        if req.env_type == "kubernetes":
            ns = req.target["namespace"]
            wl = req.target["workload"]
            if ns in self.config.policy.namespace_denylist:
                raise ValueError("Namespace is protected by policy.")
            try:
                await kubectl("-n", ns, "get", "deployment", wl, "-o", "name")
            except Exception as exc:
                raise ValueError(f"Kubernetes Deployment {ns}/{wl} could not be verified.") from exc
        token, token_hash, prefix = generate_token()
        try:
            app = self.store.create_app(tenant.id, req, token_hash, prefix)
        except sqlite3.IntegrityError as exc:
            raise ValueError("An app with this name or Kubernetes target is already registered.") from exc
        return AppRegistered(app=app, onboarding=self._build_onboarding(app, token))

    def rotate_app_token(self, tenant: TenantView, app_id: str) -> AppRegistered | None:
        token, token_hash, prefix = generate_token()
        app = self.store.rotate_app_token(tenant.id, app_id, token_hash, prefix)
        if app is None:
            return None
        return AppRegistered(app=app, onboarding=self._build_onboarding(app, token))

    def mark_telemetry_flowing(self, app: AppView, *, logs: bool = False, metrics: bool = False):
        connector = app.connector.model_copy()
        if logs:
            connector.logs_flowing = True
        if metrics:
            connector.metrics_flowing = True
        status = "connected" if app.status == "pending_telemetry" else app.status
        self.store.save_app_state(
            app.id, status, connector, app.pods, app.metrics, app.last_incident_id, now(),
        )

    async def refresh_app_connector(self, app: AppView) -> AppView:
        connector = app.connector.model_copy()
        stamp = now().timestamp()
        try:
            if app.env_type == "kubernetes":
                ns = validate_safe_id(app.target["namespace"], "namespace")
                wl = validate_safe_id(app.target["workload"], "workload")
                prom_q = f'kube_deployment_status_replicas_available{{namespace="{ns}",deployment="{wl}"}}'
                samples = await self.provider.prom(prom_q)
                connector.metrics_flowing = bool(samples)
                lines = await self.provider.logs({"namespace": ns}, stamp - 60, limit=5)
                connector.logs_flowing = any(wl in line.pod for line in lines)
            else:
                tid = validate_safe_id(app.tenant_id, "tenant_id")
                aname = validate_safe_id(app.name, "app")
                prom_q = f'last_over_time(autoheal_agent_info{{tenant_id="{tid}",app="{aname}"}}[60s])'
                samples = await self.provider.prom(prom_q)
                if samples:
                    connector.metrics_flowing = True
                lines = await self.provider.logs({"tenant_id": tid, "app": aname}, stamp - 60, limit=1)
                if lines:
                    connector.logs_flowing = True
        except Exception:
            pass

        status = app.status
        if app.env_type in {"docker", "vm"}:
            if connector.last_seen and (stamp - connector.last_seen.timestamp()) > 60:
                status = "connector_offline"
            elif status in {"pending_telemetry", "connector_offline"} and (
                connector.last_seen or connector.logs_flowing or connector.metrics_flowing
            ):
                status = "connected"
        elif status == "pending_telemetry" and (connector.logs_flowing or connector.metrics_flowing):
            status = "connected"

        last_tel = now() if (connector.logs_flowing or connector.metrics_flowing) else app.last_telemetry_at
        if connector != app.connector or status != app.status:
            self.store.save_app_state(app.id, status, connector, app.pods, app.metrics, app.last_incident_id, last_tel)
            return self.store.get_app(app.tenant_id, app.id) or app
        return app

    # ---- Incidents & Stats ----

    def approve(self, tenant: TenantView, item: Incident) -> Incident:
        if item.status != "awaiting_approval":
            raise ValueError("Incident is not awaiting approval.")
        item.approved = True
        self.store.advance(item, Step(step="Approved by operator", stage="judged", status="done"))
        if tenant.settings.autoheal_enabled:
            self.schedule(item)
        return item

    def stats(self, tenant: TenantView) -> Stats:
        apps = self.store.list_apps(tenant.id)
        items = self.store.list(tenant.id)
        today = now().date()
        resolved = [item for item in items if item.resolved_at and item.resolved_at.date() == today]
        times = [item.time_to_heal_seconds for item in items if item.verified and item.time_to_heal_seconds is not None]
        diagnosed = [item.diagnosis for item in items if item.diagnosis]
        return Stats(
            apps_total=len(apps),
            apps_healthy=sum(app.status in {"healthy", "connected"} for app in apps),
            open_incidents=sum(item.status not in TERMINAL for item in items),
            resolved_today=sum(item.status == "resolved" for item in resolved),
            avg_heal_seconds=round(sum(times) / len(times), 2) if times else 0,
            autoheal_enabled=tenant.settings.autoheal_enabled,
            ai_diagnosed_pct=round(100 * sum(item.source == "ai" for item in diagnosed) / len(diagnosed), 2) if diagnosed else 0,
            escalated_today=sum(item.status == "escalated" for item in resolved),
        )

    # ---- Agent protocol ----

    def record_heartbeat(self, app: AppView, body: AgentHeartbeat):
        if body.env_type != app.env_type:
            raise ValueError("Agent env_type does not match registered app.")
        connector = app.connector.model_copy()
        connector.last_seen = now()
        connector.version = body.version
        connector.host = body.host
        status = "connected" if app.status in {"pending_telemetry", "connector_offline"} else app.status
        self.store.save_app_state(app.id, status, connector, app.pods, app.metrics, app.last_incident_id, app.last_telemetry_at)

    async def poll_actions(self, app: AppView, wait: int, is_disconnected=None) -> list[AgentActionMessage]:
        actions = self.store.poll_pending_actions(app)
        if actions or wait <= 0:
            return actions
        event = self.action_events[app.id]
        event.clear()
        with suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), timeout=min(wait, 25))
        if is_disconnected is not None and await is_disconnected():
            event.set()
            return []
        return self.store.poll_pending_actions(app)

    def complete_action(self, app: AppView, action_id: str, body: AgentActionResult) -> dict[str, Any] | None:
        updated = self.store.complete_action(
            app,
            action_id,
            body.status,
            body.model_dump(),
        )
        if updated is not None and action_id in self.action_done_events:
            self.action_done_events[action_id].set()
        return updated

    # ---- Health ----

    async def health(self) -> Health:
        async def endpoint(url: str):
            response = await self.http.get(url, timeout=3)
            response.raise_for_status()

        checks = await asyncio.gather(
            endpoint(f"{self.config.prometheus}/-/ready"),
            endpoint(f"{self.config.loki}/ready"),
            kubectl("get", "--raw=/readyz", timeout=5),
            return_exceptions=True,
        )
        prom, loki, cluster = ("unreachable" if isinstance(item, BaseException) else "ok" for item in checks)
        groq = "disabled" if not self.default_settings.llm_enabled else self.pipeline.groq.state
        return Health(prometheus=prom, loki=loki, cluster=cluster, groq=groq)

    async def tenant_logs(
        self,
        tenant_id: str,
        app_id: str | None = None,
        limit: int = 80,
    ) -> list[LogEntry] | None:
        apps = self.store.list_apps(tenant_id)
        if app_id:
            target_app = self.store.get_app(tenant_id, app_id)
            if target_app is None:
                return None
            apps = [target_app]
        if not apps:
            return []

        start = now().timestamp() - 900
        entries: list[LogEntry] = []

        async def _fetch(app: AppView):
            try:
                if app.env_type == "kubernetes":
                    ns = validate_safe_id(app.target["namespace"], "namespace")
                    wl = validate_safe_id(app.target["workload"], "workload")
                    lines = await self.observer.provider.logs({"namespace": ns}, start, limit=limit)
                    matched = [
                        line for line in lines
                        if (
                            self.observer.provider.match_log(self.observer.inventory, line) == f"{ns}/{wl}"
                            or line.pod == wl
                            or line.pod.startswith(f"{wl}-")
                        )
                    ]
                    return app, matched
                tid = validate_safe_id(app.tenant_id, "tenant_id")
                aname = validate_safe_id(app.name, "app")
                lines = await self.observer.provider.logs({"tenant_id": tid, "app": aname}, start, limit=limit)
                return app, lines
            except Exception as exc:
                logger.warning("Live log fetch skipped for %s (%s)", app.name, type(exc).__name__)
                return app, []

        batches = await asyncio.gather(*(_fetch(item) for item in apps))
        for app, lines in batches:
            for line in lines:
                entries.append(
                    LogEntry(
                        ts=line.ts,
                        app_id=app.id,
                        app=app.name,
                        source=line.container or app.env_type,
                        line=redact(line.text),
                    )
                )
        entries.sort(key=lambda item: item.ts, reverse=True)
        return entries[:limit]
