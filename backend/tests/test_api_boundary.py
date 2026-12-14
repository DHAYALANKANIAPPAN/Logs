import httpx

from backend.app.main import create_app


async def test_only_local_browser_origins_can_mutate():
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        denied = await client.post("/api/v1/simulate/reset", headers={"Origin": "https://untrusted.example"})
        assert denied.status_code == 403
        rebinding = await client.get("/docs", headers={"Host": "untrusted.example"})
        assert rebinding.status_code == 400
