"""Run bounded, real catalog exports and verify deployment recovery through Autoheal."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from getpass import getpass
import os
from pathlib import Path
import shutil
import subprocess
from time import monotonic, sleep

import httpx

ROOT = Path(__file__).resolve().parents[1]
NAMESPACE, WORKLOAD = "pharma-demo", "pharma-catalog"
TARGET = {"namespace": NAMESPACE, "workload": WORKLOAD, "kind": "Deployment"}
API = "http://127.0.0.1:8000/api/v1"
APP = "http://127.0.0.1:18083"
EXPORT = APP + "/api/export?limit=200000"
KUBE_ENV = os.environ.copy()
if (ROOT / ".local/kubeconfig").is_file():
    KUBE_ENV.setdefault("KUBECONFIG", str(ROOT / ".local/kubeconfig"))


def kube_config():
    executable = ROOT / ".local/bin/kubectl"
    return str(executable) if executable.is_file() else shutil.which("kubectl") or "kubectl"


def kubectl(*args):
    run = subprocess.run([kube_config(), *args], env=KUBE_ENV, shell=False,
                         capture_output=True, text=True, check=True, timeout=12)
    return run.stdout.strip()


def wait_for(fn, timeout, label):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if found := fn():
            return found
        sleep(2)
    raise RuntimeError(f"Timed out waiting for {label}.")


def export_once():
    try:
        with httpx.stream("GET", EXPORT, timeout=30, trust_env=False) as response:
            return response.status_code, sum(len(chunk) for chunk in response.iter_bytes())
    except httpx.RequestError:
        return 0, 0


def total_memory():
    return kubectl("-n", NAMESPACE, "get", "deployment", WORKLOAD,
                   "-o", "jsonpath={.spec.template.spec.containers[0].resources.limits.memory}")


class Forward:
    def __init__(self):
        self.process = None

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)

    def ensure(self):
        if self.process is None or self.process.poll() is not None:
            self.process = subprocess.Popen(
                [kube_config(), "-n", NAMESPACE, "port-forward", "--address", "127.0.0.1",
                 f"service/{WORKLOAD}", "18083:8080"],
                env=KUBE_ENV, shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        try:
            return httpx.get(APP + "/ready", timeout=3, trust_env=False).status_code == 200
        except httpx.RequestError:
            return False


def main():
    if kubectl("config", "current-context") != "k3d-autoheal-demo":
        raise SystemExit("Select the dedicated k3d-autoheal-demo context.")
    token = os.getenv("AUTOHEAL_ADMIN_TOKEN") or getpass("Autoheal workspace admin token: ")
    if not token:
        raise SystemExit("Sign in to a workspace and supply its admin token.")
    before = total_memory()
    if before != "96Mi":
        raise SystemExit(f"Expected the dedicated lab deployment at 96Mi. Current limit is {before}.")
    forward = Forward()
    with ExitStack() as stack:
        stack.callback(forward.stop)
        saas = stack.enter_context(httpx.Client(base_url=API + "/", headers={"Authorization": "Bearer " + token},
                                               timeout=10, trust_env=False))

        def api(method, route, **kwargs):
            response = saas.request(method, route, **kwargs)
            if response.is_error:
                # The request and headers include an admin credential. Print only the status.
                raise RuntimeError(f"Autoheal {method} {route} returned HTTP {response.status_code}.")
            return response.json()

        wait_for(forward.ensure, 60, "pharma catalog readiness")
        catalog = httpx.get(APP + "/api/analytics", timeout=15, trust_env=False).raise_for_status().json()
        if catalog["dataset"]["records"] < 200_000:
            raise RuntimeError("This profile requires the full Kaggle catalog.")
        settings = api("GET", "settings")
        if not settings["autoheal_enabled"] or settings["dry_run"] or settings["require_approval"]:
            raise RuntimeError("Use a dedicated workspace configured for automatic, live remediation.")
        registered = next((app for app in api("GET", "apps") if app["target"] == TARGET), None)
        if registered is None:
            registered = api("POST", "apps", json={
                "name": WORKLOAD, "env_type": "kubernetes", "target": TARGET,
            })["app"]
        app_id = registered["id"]

        def incidents():
            return [event for event in api("GET", "incidents") if event["app_id"] == app_id]

        known = {event["id"] for event in incidents()}
        print(f"PASS Kaggle catalog has {catalog['dataset']['records']} records", flush=True)
        print(f"PASS workspace app {app_id} registered with {NAMESPACE}/{WORKLOAD} at {before}", flush=True)
        for attempt in range(3):
            if not forward.ensure():
                break
            with ThreadPoolExecutor(max_workers=2) as clients:
                responses = list(clients.map(lambda _: export_once(), range(2)))
            print(f"Catalog export round {attempt + 1} (HTTP status, bytes): {responses}", flush=True)
            if any(status == 0 for status, _ in responses):
                break
            sleep(3)
        forward.stop()

        def matching():
            return next((event for event in incidents()
                         if event["id"] not in known and event["signal"]["rule_id"] in {"oom_killed", "high_memory"}), None)

        detected = wait_for(matching, 125, "Autoheal memory incident from Kubernetes telemetry")
        inc_id = detected["id"]
        print(f"PASS detected {detected['signal']['rule_id']} on {detected['pod']} as {inc_id}", flush=True)

        def finished():
            item = api("GET", f"incidents/{inc_id}")
            if item["status"] in {"resolved", "escalated", "failed"}:
                return item
            return None

        result = wait_for(finished, 180, "remediation and post-heal verification")
        after = total_memory()
        if not (result["status"] == "resolved" and result["verified"] and result["executed_action"] == "increase_memory_limit"
                and result["executor"] == "k8s" and after == "512Mi"):
            raise RuntimeError(f"Unexpected incident outcome {result['status']} with memory {before} → {after}: {result['outcome_reason']}")
        wait_for(forward.ensure, 45, "readiness after remediation")
        with ThreadPoolExecutor(max_workers=2) as clients:
            recovered = list(clients.map(lambda _: export_once(), range(2)))
        if any(status != 200 or size == 0 for status, size in recovered):
            raise RuntimeError(f"Recovery export check failed: {recovered}")
        print(f"PASS kubectl memory {before} → {after}. Autoheal {inc_id} resolved and verified.", flush=True)
        print(f"PASS equivalent concurrent catalog exports completed after recovery: {recovered}", flush=True)
        print("Verification:", [(check["name"], check["passed"]) for check in result["verification"]["checks"]])


if __name__ == "__main__":
    main()
