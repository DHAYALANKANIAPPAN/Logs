import httpx
import pytest

from backend.app.config import Config
from backend.app.main import create_app


@pytest.mark.parametrize(
    "bad_name",
    [
        'x"} or vector(1) #',
        "../etc/passwd",
        "bad name",
        "app\nline",
        "a..b",
        "-leading-dash",
        "a" * 64,
    ],
)
async def test_rejects_unsafe_identifiers_with_422(tmp_path, monkeypatch, bad_name):
    monkeypatch.setenv("AUTOHEAL_DATA_DIR", str(tmp_path))
    config = Config()
    config.data_dir = tmp_path
    app = create_app(config)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            t_bad = await client.post("/api/v1/tenants", json={"name": bad_name})
            assert t_bad.status_code == 422

            t_ok = await client.post("/api/v1/tenants", json={"name": "valid-tenant"})
            assert t_ok.status_code == 201
            headers = {"Authorization": f"Bearer {t_ok.json()['admin_token']}"}

            app_bad = await client.post(
                "/api/v1/apps",
                headers=headers,
                json={"name": bad_name, "env_type": "docker", "target": {"container_name": "valid-container"}},
            )
            assert app_bad.status_code == 422

            target_bad = await client.post(
                "/api/v1/apps",
                headers=headers,
                json={"name": "valid-app", "env_type": "docker", "target": {"container_name": bad_name}},
            )
            assert target_bad.status_code == 422

            vm_bad = await client.post(
                "/api/v1/apps",
                headers=headers,
                json={"name": "valid-vm", "env_type": "vm", "target": {"unit": bad_name}},
            )
            assert vm_bad.status_code == 422
