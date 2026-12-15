from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response

from .auth import client_ip, require_ingest_app, require_tenant
from .config import Config
from .runtime import Runtime
from .schemas import (
    Ack,
    AgentActionMessage,
    AgentActionResult,
    AgentHeartbeat,
    AppRegister,
    AppRegistered,
    AppView,
    EnableAutoheal,
    Health,
    Incident,
    LogEntry,
    Settings,
    SettingsPatch,
    Stats,
    Status,
    TenantCreate,
    TenantCreated,
    TenantView,
)

PREFIX = "/api/v1"


def create_app(config: Config | None = None) -> FastAPI:
    config = config or Config()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        async with httpx.AsyncClient(timeout=8, trust_env=False) as http:
            service = Runtime(config, http)
            application.state.runtime = service
            await service.start()
            try:
                yield
            finally:
                await service.stop()

    api = FastAPI(title="Autoheal SaaS API", version="0.2.0", lifespan=lifespan)
    api.add_middleware(
        CORSMiddleware,
        allow_origins=config.origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )
    api.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "host.docker.internal", "testserver"],
    )

    @api.middleware("http")
    async def protect_local_mutations(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"POST", "DELETE"} and origin is not None and origin not in config.origins:
            return JSONResponse({"detail": "This browser origin cannot change the workspace."}, status_code=403)
        return await call_next(request)

    def runtime(request: Request) -> Runtime:
        return request.app.state.runtime

    Service = Annotated[Runtime, Depends(runtime)]
    Tenant = Annotated[TenantView, Depends(require_tenant)]
    IngestApp = Annotated[AppView, Depends(require_ingest_app)]

    def find_incident(service: Runtime, tenant_id: str, incident_id: str) -> Incident:
        if item := service.store.get(incident_id, tenant_id=tenant_id):
            return item
        raise HTTPException(404, "Incident not found.")

    # ---- Public Health ----

    @api.get("/health", response_model=Health)
    async def health(service: Service):
        return await service.health()

    # ---- Tenants ----

    @api.post(PREFIX + "/tenants", response_model=TenantCreated, status_code=201)
    async def create_tenant(request: Request, service: Service, body: TenantCreate):
        if not service.tenant_create_limiter.record(client_ip(request)):
            raise HTTPException(429, "Too many workspace creation requests.")
        return service.create_tenant(body.name)

    @api.get(PREFIX + "/tenant", response_model=TenantView)
    async def get_tenant(tenant: Tenant):
        return tenant

    @api.delete(PREFIX + "/tenant", response_model=Ack)
    async def delete_tenant(service: Service, tenant: Tenant):
        service.store.delete_tenant(tenant.id)
        return Ack(detail="Workspace deleted.")

    # ---- Per-Tenant Settings ----

    @api.get(PREFIX + "/settings", response_model=Settings)
    async def get_settings(tenant: Tenant):
        return tenant.settings

    @api.post(PREFIX + "/settings", response_model=Settings)
    async def update_settings(service: Service, tenant: Tenant, body: SettingsPatch):
        return service.change_settings(tenant, body)

    @api.post(PREFIX + "/settings/autoheal", response_model=Settings)
    async def enable_autoheal(service: Service, tenant: Tenant, body: EnableAutoheal):
        return service.change_settings(tenant, SettingsPatch(autoheal_enabled=body.enabled))

    # ---- Apps ----

    @api.post(PREFIX + "/apps", response_model=AppRegistered, status_code=201)
    async def register_app(service: Service, tenant: Tenant, body: AppRegister):
        try:
            return await service.register_app(tenant, body)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get(PREFIX + "/apps", response_model=list[AppView])
    async def list_apps(service: Service, tenant: Tenant):
        apps = service.store.list_apps(tenant.id)
        return [await service.refresh_app_connector(app) for app in apps]

    @api.get(PREFIX + "/apps/{app_id}", response_model=AppView)
    async def get_app(service: Service, tenant: Tenant, app_id: str):
        app = service.store.get_app(tenant.id, app_id)
        if app is None:
            raise HTTPException(404, "App not found.")
        return await service.refresh_app_connector(app)

    @api.delete(PREFIX + "/apps/{app_id}", response_model=Ack)
    async def delete_app(service: Service, tenant: Tenant, app_id: str):
        if not service.store.delete_app(tenant.id, app_id):
            raise HTTPException(404, "App not found.")
        return Ack(detail="App removed.")

    @api.post(PREFIX + "/apps/{app_id}/rotate-token", response_model=AppRegistered)
    async def rotate_token(service: Service, tenant: Tenant, app_id: str):
        result = service.rotate_app_token(tenant, app_id)
        if result is None:
            raise HTTPException(404, "App not found.")
        return result

    @api.post(PREFIX + "/apps/{app_id}/reset-budget", response_model=Ack)
    async def reset_app_budget(service: Service, tenant: Tenant, app_id: str):
        if not service.store.reset_app_budget(tenant.id, app_id):
            raise HTTPException(404, "App not found.")
        return Ack(detail="App cooldown and recurrence budget cleared.")

    # ---- Incidents & Stats ----

    @api.get(PREFIX + "/incidents", response_model=list[Incident])
    async def incidents(
        service: Service,
        tenant: Tenant,
        status: Status | None = None,
        app: Annotated[str | None, Query(max_length=190)] = None,
    ):
        return service.store.list(tenant.id, status, app)

    @api.get(PREFIX + "/incidents/{incident_id}", response_model=Incident)
    async def incident(service: Service, tenant: Tenant, incident_id: str):
        return find_incident(service, tenant.id, incident_id)

    @api.post(PREFIX + "/incidents/{incident_id}/approve", response_model=Incident)
    async def approve(service: Service, tenant: Tenant, incident_id: str):
        item = find_incident(service, tenant.id, incident_id)
        try:
            return service.approve(tenant, item)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get(PREFIX + "/stats", response_model=Stats)
    async def stats(service: Service, tenant: Tenant):
        return service.stats(tenant)

    @api.get(PREFIX + "/logs", response_model=list[LogEntry])
    async def logs(
        service: Service,
        tenant: Tenant,
        app_id: Annotated[str | None, Query(max_length=64)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 80,
    ):
        items = await service.tenant_logs(tenant.id, app_id=app_id, limit=limit)
        if items is None:
            raise HTTPException(404, "App not found.")
        return items

    # ---- Agent Protocol ----

    @api.post("/agent/v1/heartbeat", response_model=Ack)
    async def agent_heartbeat(service: Service, app: IngestApp, body: AgentHeartbeat):
        try:
            service.record_heartbeat(app, body)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return Ack(detail="Heartbeat recorded.")

    @api.get("/agent/v1/actions/next", response_model=list[AgentActionMessage])
    async def agent_next_actions(
        request: Request,
        service: Service,
        app: IngestApp,
        wait: Annotated[int, Query(ge=0, le=25)] = 20,
    ):
        return await service.poll_actions(app, wait, is_disconnected=request.is_disconnected)

    @api.post("/agent/v1/actions/{action_id}/result", response_model=Ack)
    async def agent_action_result(
        service: Service,
        app: IngestApp,
        action_id: str,
        body: AgentActionResult,
    ):
        updated = service.complete_action(app, action_id, body)
        if updated is None:
            raise HTTPException(404, "Action not found.")
        return Ack(detail="Action result recorded.")

    # ---- Ingest Gateway ----

    @api.post("/ingest/v1/loki/push")
    async def ingest_loki(request: Request, service: Service, app: IngestApp):
        body = await request.body()
        headers = {}
        if ct := request.headers.get("content-type"):
            headers["Content-Type"] = ct
        if ce := request.headers.get("content-encoding"):
            headers["Content-Encoding"] = ce
        upstream = await service.http.post(
            f"{service.config.loki}/loki/api/v1/push",
            content=body,
            headers=headers,
            timeout=10,
        )
        if 200 <= upstream.status_code < 300:
            service.mark_telemetry_flowing(app, logs=True)
        return Response(content=upstream.content, status_code=upstream.status_code)

    @api.post("/ingest/v1/prom/write")
    async def ingest_prom(request: Request, service: Service, app: IngestApp):
        body = await request.body()
        headers = {}
        if ct := request.headers.get("content-type"):
            headers["Content-Type"] = ct
        if ce := request.headers.get("content-encoding"):
            headers["Content-Encoding"] = ce
        if ver := request.headers.get("x-prometheus-remote-write-version"):
            headers["X-Prometheus-Remote-Write-Version"] = ver
        upstream = await service.http.post(
            f"{service.config.prometheus}/api/v1/write",
            content=body,
            headers=headers,
            timeout=10,
        )
        if 200 <= upstream.status_code < 300:
            service.mark_telemetry_flowing(app, metrics=True)
        return Response(content=upstream.content, status_code=upstream.status_code)

    return api


app = create_app()
