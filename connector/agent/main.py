from __future__ import annotations

import asyncio
import logging
import socket

import httpx
from prometheus_client import start_http_server

from .config import AgentConfig
from .metrics import MetricsCollector
from .operations import ActionExecutor

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("autoheal-agent")


def _make_docker_client(env_type: str):
    if env_type != "docker":
        return None
    import docker

    return docker.from_env()


async def run_agent(cfg: AgentConfig | None = None):
    cfg = cfg or AgentConfig.from_env()
    docker_client = _make_docker_client(cfg.env_type)
    collector = MetricsCollector(cfg, docker_client=docker_client)
    executor = ActionExecutor(cfg, docker_client=docker_client)
    start_http_server(cfg.metrics_port)
    logger.info("Autoheal agent listening on :%d for %s target=%s", cfg.metrics_port, cfg.env_type, cfg.target)

    headers = {"Authorization": f"Bearer {cfg.token}"}
    hostname = socket.gethostname()

    async def metrics_loop():
        while True:
            try:
                await asyncio.to_thread(collector.refresh)
            except Exception as exc:
                logger.warning("Metrics refresh failed (%s)", type(exc).__name__)
            await asyncio.sleep(5)

    async def heartbeat_loop(client: httpx.AsyncClient):
        backoff = 1
        while True:
            try:
                resp = await client.post(
                    f"{cfg.saas_url}/agent/v1/heartbeat",
                    headers=headers,
                    json={
                        "version": cfg.version,
                        "host": hostname,
                        "env_type": cfg.env_type,
                        "targets": [cfg.target],
                        "capabilities": sorted(cfg.allowed_actions),
                    },
                    timeout=10,
                )
                resp.raise_for_status()
                backoff = 1
                await asyncio.sleep(15)
            except Exception as exc:
                logger.warning("Heartbeat failed (%s); retrying in %ds", type(exc).__name__, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def poll_loop(client: httpx.AsyncClient):
        backoff = 1
        while True:
            try:
                resp = await client.get(
                    f"{cfg.saas_url}/agent/v1/actions/next",
                    headers=headers,
                    params={"wait": cfg.poll_wait},
                    timeout=cfg.poll_wait + 10,
                )
                resp.raise_for_status()
                backoff = 1
                actions = resp.json()
                for action in actions:
                    logger.info("Received action %s (%s)", action.get("id"), action.get("action_type"))
                    result = await asyncio.to_thread(executor.execute, action)
                    await asyncio.to_thread(collector.refresh)
                    post = await client.post(
                        f"{cfg.saas_url}/agent/v1/actions/{action['id']}/result",
                        headers=headers,
                        json=result,
                        timeout=10,
                    )
                    post.raise_for_status()
                    logger.info("Reported action %s result=%s", action.get("id"), result.get("status"))
            except Exception as exc:
                logger.warning("Action poll failed (%s); retrying in %ds", type(exc).__name__, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async with httpx.AsyncClient(trust_env=False) as client:
        await asyncio.gather(metrics_loop(), heartbeat_loop(client), poll_loop(client))


def main():
    asyncio.run(run_agent())


if __name__ == "__main__":
    main()
