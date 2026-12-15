import httpx

from backend.app.config import Config
from backend.app.main import create_app


async def test_api_boundaries_and_simulate_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOHEAL_DATA_DIR", str(tmp_path))
    config = Config()
    config.data_dir = tmp_path
    app = create_app(config)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            health = await client.get("/health")
            assert health.status_code == 200

            denied = await client.post("/api/v1/apps", headers={"Origin": "https://untrusted.example"})
            assert denied.status_code == 403

            rebinding = await client.get("/docs", headers={"Host": "untrusted.example"})
            assert rebinding.status_code == 400

            for method, path in (
                ("POST", "/api/v1/simulate"),
                ("GET", "/api/v1/simulate/scenarios"),
                ("POST", "/api/v1/simulate/reset"),
            ):
                resp = await client.request(method, path)
                assert resp.status_code == 404

            for method, path in (
                ("GET", "/api/v1/tenant"),
                ("GET", "/api/v1/apps"),
                ("GET", "/api/v1/incidents"),
                ("GET", "/api/v1/settings"),
                ("GET", "/api/v1/stats"),
                ("GET", "/agent/v1/actions/next?wait=0"),
                ("POST", "/ingest/v1/loki/push"),
            ):
                resp = await client.request(method, path)
                assert resp.status_code == 401
