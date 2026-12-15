import subprocess
import yaml

from backend.app.config import Config
from backend.app.onboarding import generate_onboarding
from backend.app.schemas import AppView, MetricsTarget, now


def test_docker_onboarding_bundle_parses_yaml_and_labels():
    config = Config()
    app = AppView(
        id="app-123",
        tenant_id="ten-abc",
        name="payments-api",
        env_type="docker",
        target={"container_name": "payments-api"},
        metrics_config=MetricsTarget(scrape_target="host.docker.internal:8080", path="/metrics"),
        created_at=now(),
    )
    bundle = generate_onboarding(config, app, "ah_12345678_secret")
    assert bundle.token_shown_once is True
    assert bundle.command == "docker compose -f autoheal-connector.yml up -d"
    by_path = {f.path: f.content for f in bundle.files}
    compose = yaml.safe_load(by_path["autoheal-connector.yml"])
    promtail = yaml.safe_load(by_path["promtail-config.yml"])
    prom = yaml.safe_load(by_path["prometheus-agent.yml"])

    assert compose["services"]["autoheal-agent"]["environment"]["AUTOHEAL_TOKEN"] == "ah_12345678_secret"
    assert compose["services"]["autoheal-agent"]["environment"]["AUTOHEAL_TARGET_CONTAINER"] == "payments-api"
    assert "host.docker.internal:127.0.0.1" in compose["services"]["promtail"]["extra_hosts"]
    assert promtail["clients"][0]["bearer_token"] == "ah_12345678_secret"
    assert prom["global"]["external_labels"]["tenant_id"] == "ten-abc"
    assert prom["global"]["external_labels"]["app"] == "payments-api"
    assert any(cfg["job_name"] == "app-metrics" for cfg in prom["scrape_configs"])

    config.docker_host_network = False
    bridge_bundle = generate_onboarding(config, app, "ah_12345678_secret")
    bridge_compose = yaml.safe_load(bridge_bundle.files[0].content)
    assert "host.docker.internal:host-gateway" in bridge_compose["services"]["promtail"]["extra_hosts"]


def test_vm_onboarding_script_valid_bash_syntax():
    config = Config()
    app = AppView(
        id="app-456",
        tenant_id="ten-abc",
        name="payments-vm",
        env_type="vm",
        target={"unit": "payments-api.service", "log_paths": ["/var/log/payments.log"]},
        metrics_config=MetricsTarget(scrape_target="host.docker.internal:8096", path="/metrics"),
        created_at=now(),
    )
    bundle = generate_onboarding(config, app, "ah_12345678_secret")
    assert len(bundle.files) == 1
    script = bundle.files[0].content
    proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "ah_12345678_secret" in script
    assert "payments-api.service" in script
    assert "http://127.0.0.1:8000" in script
    assert "127.0.0.1:8096" in script
    assert "host.docker.internal" not in script
    assert "regex: 'payments-api\\.service'" in script
    assert "--web.listen-address=127.0.0.1:19090" in script
    assert "systemctl restart autoheal-agent.service autoheal-promtail.service autoheal-prom-agent.service" in script
    assert "agent/main.py" in script
