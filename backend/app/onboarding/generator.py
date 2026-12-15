import base64

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ..config import ROOT, Config
from ..schemas import AppView, OnboardingBundle, OnboardingFile, validate_safe_id

TEMPLATES_DIR = ROOT / "connector/templates"
_ENV = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=False,
    undefined=StrictUndefined,
    keep_trailing_newline=True,
)


def _render(template_name: str, context: dict) -> str:
    return _ENV.get_template(template_name).render(**context)


def _load_agent_files() -> dict[str, str]:
    agent_dir = ROOT / "connector/agent"
    return {
        path.name: base64.b64encode(path.read_bytes()).decode("ascii")
        for path in sorted(agent_dir.glob("*.py"))
    }


def generate_onboarding(config: Config, app: AppView, ingest_token: str) -> OnboardingBundle:
    validate_safe_id(app.tenant_id, "tenant_id")
    validate_safe_id(app.name, "app")
    if app.env_type == "kubernetes":
        ns = validate_safe_id(app.target["namespace"], "namespace")
        wl = validate_safe_id(app.target["workload"], "workload")
        return OnboardingBundle(
            token_shown_once=True,
            summary=f"Managed-cluster monitoring enabled for Kubernetes Deployment {ns}/{wl}.",
            command=f"kubectl get deploy -n {ns} {wl}",
            files=[],
            notes=[
                "Observed automatically through the cluster's Promtail, Prometheus, and kube-state-metrics.",
                "In-cluster connector Helm chart for external Kubernetes clusters is on the roadmap.",
            ],
        )

    scrape_target = app.metrics_config.scrape_target if app.metrics_config else ""
    metrics_path = app.metrics_config.path if app.metrics_config else "/metrics"

    if app.env_type == "docker":
        container_name = validate_safe_id(app.target["container_name"], "container_name")
        ctx = {
            "public_url": config.public_url,
            "ingest_token": ingest_token,
            "tenant_id": app.tenant_id,
            "app_name": app.name,
            "env_type": "docker",
            "host_label": "docker-host",
            "container_name": container_name,
            "container_name_regex": container_name.replace(".", r"\."),
            "scrape_target": scrape_target,
            "metrics_path": metrics_path,
            "use_host_network": config.docker_host_network,
        }
        return OnboardingBundle(
            token_shown_once=True,
            summary=f"Run this Compose stack on the Docker host running {container_name}.",
            command="docker compose -f autoheal-connector.yml up -d",
            files=[
                OnboardingFile(
                    path="autoheal-connector.yml",
                    language="yaml",
                    content=_render("docker-compose.yml.j2", ctx),
                ),
                OnboardingFile(
                    path="promtail-config.yml",
                    language="yaml",
                    content=_render("promtail-config.yml.j2", ctx),
                ),
                OnboardingFile(
                    path="prometheus-agent.yml",
                    language="yaml",
                    content=_render("prometheus-agent.yml.j2", ctx),
                ),
            ],
            notes=[
                f"Mounts /var/run/docker.sock so the agent can restart or resize {container_name} only.",
                "Local allowlist rejects any operation or container outside its configuration.",
                "Outbound HTTP/HTTPS only; rotate the token in App detail if compromised.",
            ],
        )

    unit_name = validate_safe_id(app.target["unit"], "unit")
    vm_scrape_target = (
        f"127.0.0.1:{scrape_target.split(':', 1)[1]}"
        if scrape_target.startswith("host.docker.internal:")
        else ("127.0.0.1" if scrape_target == "host.docker.internal" else scrape_target)
    )
    ctx = {
        "public_url": config.vm_public_url,
        "ingest_token": ingest_token,
        "tenant_id": app.tenant_id,
        "app_name": app.name,
        "env_type": "vm",
        "unit_name": unit_name,
        "unit_name_regex": unit_name.replace(".", r"\."),
        "log_paths": list(app.target.get("log_paths", [])),
        "scrape_target": vm_scrape_target,
        "metrics_path": metrics_path,
        "agent_files": _load_agent_files(),
    }
    return OnboardingBundle(
        token_shown_once=True,
        summary=f"Run this installer on the Linux host running systemd unit {unit_name}.",
        command="sudo bash install-autoheal-connector.sh",
        files=[
            OnboardingFile(
                path="install-autoheal-connector.sh",
                language="bash",
                content=_render("install-autoheal-connector.sh.j2", ctx),
            )
        ],
        notes=[
            "Installs promtail, prometheus agent, and autoheal-agent under /etc/autoheal-connector and systemd.",
            f"Agent executes only restart_service and increase_memory_limit on {unit_name}.",
            "Outbound HTTP/HTTPS only; token is shown once.",
        ],
    )
