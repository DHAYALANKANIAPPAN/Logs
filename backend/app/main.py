from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from .config import Config
from .providers.k8s import KubeError
from .runtime import Runtime
from .schemas import Ack, App, EnableAutoheal, Health, Incident, ScenarioView, Settings, SettingsPatch, Simulate, Stats, Status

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

    api = FastAPI(title="Autoheal API", version="0.1.0", lifespan=lifespan)
    api.add_middleware(CORSMiddleware, allow_origins=config.origins, allow_methods=["GET", "POST"],
                       allow_headers=["Content-Type"])
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @api.middleware("http")
    async def protect_local_mutations(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method == "POST" and origin is not None and origin not in config.origins:
            return JSONResponse({"detail": "This browser origin cannot change the local demo."}, status_code=403)
        return await call_next(request)

    def runtime(request: Request) -> Runtime:
        return request.app.state.runtime

    Service = Annotated[Runtime, Depends(runtime)]

    def find(service: Runtime, incident_id: str) -> Incident:
        if item := service.store.get(incident_id):
            return item
        raise HTTPException(404, "Incident not found.")

    @api.get(PREFIX + "/health", response_model=Health)
    async def health(service: Service):
        return await service.health()

    @api.get(PREFIX + "/apps", response_model=list[App])
    async def apps(service: Service):
        return service.apps()

    @api.get(PREFIX + "/incidents", response_model=list[Incident])
    async def incidents(service: Service, status: Status | None = None,
                        app: Annotated[str | None, Query(max_length=190)] = None):
        return service.store.list(status, app)

    @api.get(PREFIX + "/incidents/{incident_id}", response_model=Incident)
    async def incident(service: Service, incident_id: str):
        return find(service, incident_id)

    @api.post(PREFIX + "/incidents/{incident_id}/approve", response_model=Incident)
    async def approve(service: Service, incident_id: str):
        try:
            return service.approve(find(service, incident_id))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get(PREFIX + "/stats", response_model=Stats)
    async def stats(service: Service):
        return service.stats()

    @api.get(PREFIX + "/simulate/scenarios", response_model=list[ScenarioView])
    async def scenarios(service: Service):
        return service.chaos.views()

    @api.post(PREFIX + "/simulate", response_model=Ack, status_code=202)
    async def simulate(service: Service, body: Simulate):
        try:
            await service.trigger(body.scenario, body.target_app)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (KubeError, httpx.HTTPError) as exc:
            raise HTTPException(502, f"Demo injection failed ({type(exc).__name__}). Check the demo cluster and reset the scenario.") from exc
        return Ack(detail="Scenario triggered.")

    @api.post(PREFIX + "/simulate/reset", response_model=Ack)
    async def reset(service: Service):
        try:
            await service.reset()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (KubeError, httpx.HTTPError) as exc:
            raise HTTPException(502, f"Demo reset failed ({type(exc).__name__}). Check demo Deployment readiness.") from exc
        return Ack(detail="Demo baseline restored.")

    @api.get(PREFIX + "/settings", response_model=Settings)
    async def get_settings(service: Service):
        return service.settings

    @api.post(PREFIX + "/settings", response_model=Settings)
    async def settings(service: Service, body: SettingsPatch):
        return service.change_settings(body)

    @api.post(PREFIX + "/settings/autoheal", response_model=Settings)
    async def enable_autoheal(service: Service, body: EnableAutoheal):
        return service.change_settings(SettingsPatch(autoheal_enabled=body.enabled))

    return api


app = create_app()
