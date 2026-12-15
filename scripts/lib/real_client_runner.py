#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = ROOT / "external-client-sample"

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
RESET = "\033[0m"


def log_pass(msg: str):
    print(f"{GREEN}PASS{RESET}  {msg}", flush=True)


def log_fail(msg: str):
    print(f"{RED}FAIL{RESET}  {msg}", file=sys.stderr, flush=True)


def log_info(msg: str):
    print(f"{YELLOW}INFO{RESET}  {msg}", flush=True)


def run_cmd(argv: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, text=True, capture_output=True, check=check, shell=False)


def assign_test_connector_ports(directory: Path):
    compose_path = directory / "autoheal-connector.yml"
    compose = yaml.safe_load(compose_path.read_text())
    agent = compose["services"]["autoheal-agent"]
    if agent.get("network_mode") != "host":
        return
    with socket.socket() as agent_listener, socket.socket() as prom_listener, socket.socket() as log_listener:
        listeners = (agent_listener, prom_listener, log_listener)
        for listener in listeners:
            listener.bind(("127.0.0.1", 0))
        agent_port, prom_port, log_port = (listener.getsockname()[1] for listener in listeners)
    agent["environment"]["AUTOHEAL_METRICS_PORT"] = str(agent_port)
    prom = compose["services"]["prom-agent"]
    prom["command"] = [f"--web.listen-address=127.0.0.1:{prom_port}"
                       if arg.startswith("--web.listen-address=") else arg for arg in prom["command"]]
    compose_path.write_text(yaml.safe_dump(compose, sort_keys=False))

    scrape_path = directory / "prometheus-agent.yml"
    scrape = yaml.safe_load(scrape_path.read_text())
    for job in scrape["scrape_configs"]:
        if job["job_name"] == "autoheal-agent":
            job["static_configs"][0]["targets"] = [f"autoheal-agent:{agent_port}"]
    scrape_path.write_text(yaml.safe_dump(scrape, sort_keys=False))

    logs_path = directory / "promtail-config.yml"
    logs = yaml.safe_load(logs_path.read_text())
    logs["server"]["http_listen_port"] = log_port
    logs_path.write_text(yaml.safe_dump(logs, sort_keys=False))


def docker_inspect(name: str) -> dict:
    proc = run_cmd(["docker", "inspect", name])
    return json.loads(proc.stdout)[0]


def wait_http_ok(url: str, timeout: int = 60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=3)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(1)
    raise TimeoutError(f"Timed out waiting for {url}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", choices=["docker", "k8s", "vm"], default="docker")
    parser.add_argument("--llm", choices=["on", "off"], default="on")
    parser.add_argument("--scenarios", default="crash,leak,errors")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--saas-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    saas = args.saas_url.rstrip("/")

    if args.env == "vm":
        if not shutil.which("systemctl") or run_cmd(["systemctl", "status"], check=False).returncode != 0:
            print("SKIP vm: systemd user/system manager unavailable in this environment.")
            return 0
        if os.geteuid() != 0 and run_cmd(["sudo", "-n", "true"], check=False).returncode != 0:
            print("SKIP vm: passwordless sudo is required for automated VM connector test.")
            return 0

    client = httpx.Client(base_url=saas, timeout=15, trust_env=False)
    health = client.get("/health")
    health.raise_for_status()
    hdata = health.json()
    if hdata.get("prometheus") != "ok" or hdata.get("loki") != "ok":
        log_fail(f"SaaS telemetry not ready: {hdata}")
        return 1
    log_pass(f"SaaS /health ok (groq={hdata.get('groq')})")

    run_id = hex(int(time.time()))[2:]
    tenant_name = f"real-test-{run_id}"
    t_resp = client.post("/api/v1/tenants", json={"name": tenant_name})
    t_resp.raise_for_status()
    t_data = t_resp.json()
    admin_token = t_data["admin_token"]
    headers = {"Authorization": f"Bearer {admin_token}"}
    log_pass(f"Created workspace {tenant_name} ({t_data['tenant']['id']})")

    llm_enabled = args.llm == "on"
    client.post(
        "/api/v1/settings",
        headers=headers,
        json={"autoheal_enabled": True, "dry_run": False, "require_approval": False, "llm_enabled": llm_enabled},
    ).raise_for_status()

    conn_dir = Path(tempfile.mkdtemp(prefix="autoheal-conn-"))
    summary: list[dict] = []

    def cleanup():
        if args.keep:
            log_info(f"--keep set; connector files kept at {conn_dir}")
            return
        if args.env == "docker":
            if (conn_dir / "autoheal-connector.yml").exists():
                run_cmd(["docker", "compose", "-f", "autoheal-connector.yml", "down", "-v"], cwd=conn_dir, check=False)
            run_cmd(["docker", "compose", "down", "-v"], cwd=SAMPLE_DIR, check=False)
        elif args.env == "k8s":
            run_cmd(["kubectl", "delete", "-f", str(SAMPLE_DIR / "k8s/deployment.yaml"), "--ignore-not-found"], check=False)
        shutil.rmtree(conn_dir, ignore_errors=True)
        try:
            client.delete("/api/v1/tenant", headers=headers)
        except Exception:
            pass

    try:
        # 1. Start external sample app
        if args.env == "docker":
            run_cmd(["docker", "compose", "down", "-v"], cwd=SAMPLE_DIR, check=False)
            run_cmd(["docker", "compose", "up", "-d", "--build"], cwd=SAMPLE_DIR)
            wait_http_ok("http://127.0.0.1:8080/health", timeout=60)
            log_pass("External payments-api started on :8080")
            reg_payload = {
                "name": "payments-api",
                "env_type": "docker",
                "target": {"container_name": "payments-api"},
                "metrics": {"scrape_target": "host.docker.internal:8080", "path": "/metrics"},
            }
        elif args.env == "k8s":
            run_cmd(["docker", "build", "-t", "external-payments-api:dev", "."], cwd=SAMPLE_DIR)
            run_cmd(["k3d", "image", "import", "external-payments-api:dev", "-c", "autoheal-demo"], check=False)
            run_cmd(["kubectl", "apply", "-f", str(SAMPLE_DIR / "k8s/deployment.yaml")])
            run_cmd(["kubectl", "-n", "client-demo", "rollout", "status", "deployment/payments-api", "--timeout=90s"])
            log_pass("External payments-api deployed to k8s client-demo namespace")
            reg_payload = {
                "name": "payments-api",
                "env_type": "kubernetes",
                "target": {"namespace": "client-demo", "workload": "payments-api", "kind": "Deployment"},
            }
        else:
            log_fail("VM mode requires root/systemd")
            return 1

        # 2. Onboard via /api/v1/apps
        reg = client.post("/api/v1/apps", headers=headers, json=reg_payload)
        reg.raise_for_status()
        reg_json = reg.json()
        app_id = reg_json["app"]["id"]
        onboarding = reg_json["onboarding"]
        for f in onboarding["files"]:
            target_file = conn_dir / f["path"]
            target_file.write_text(f["content"], encoding="utf-8")

        if args.env == "docker":
            assign_test_connector_ports(conn_dir)
            run_cmd(["docker", "compose", "-f", "autoheal-connector.yml", "up", "-d"], cwd=conn_dir)
            # Emit one log line & wait for connector heartbeat + logs + metrics
            httpx.get("http://127.0.0.1:8080/health", timeout=5)
            httpx.post("http://127.0.0.1:8080/payments", json={"amount": 10, "currency": "USD"}, timeout=5)

        deadline = time.monotonic() + 120
        connected_app = None
        while time.monotonic() < deadline:
            cur = client.get(f"/api/v1/apps/{app_id}", headers=headers).json()
            conn = cur["connector"]
            if cur["status"] in {"connected", "healthy"} and conn["metrics_flowing"] and conn["logs_flowing"]:
                if args.env != "docker" or conn["last_seen"]:
                    connected_app = cur
                    break
            time.sleep(2)
        if not connected_app:
            log_fail(f"Connector did not become connected within 120s: {client.get(f'/api/v1/apps/{app_id}', headers=headers).json()}")
            return 1
        c = connected_app["connector"]
        log_pass(
            f"App connected (status={connected_app['status']}, heartbeat={bool(c['last_seen'])}, "
            f"logs_flowing={c['logs_flowing']}, metrics_flowing={c['metrics_flowing']})"
        )

        # 3. Baseline normal traffic
        run_cmd([sys.executable, str(SAMPLE_DIR / "loadgen.py"), "--mode", "normal", "--duration", "30"])
        cur_app = client.get(f"/api/v1/apps/{app_id}", headers=headers).json()
        incs = client.get("/api/v1/incidents", headers=headers).json()
        if cur_app["status"] not in {"healthy", "connected"} or len(incs) != 0:
            log_fail(f"Baseline check failed: status={cur_app['status']}, incidents={len(incs)}")
            return 1
        log_pass("Baseline 30s normal traffic: healthy with 0 incidents")

        def wait_new_incident(known_ids: set[str], allowed_rules: set[str], timeout: int = 90) -> tuple[dict, float]:
            t0 = time.monotonic()
            dl = t0 + timeout
            while time.monotonic() < dl:
                items = client.get("/api/v1/incidents", headers=headers).json()
                for item in items:
                    if item["id"] not in known_ids and item["signal"]["rule_id"] in allowed_rules:
                        return item, round(time.monotonic() - t0, 1)
                time.sleep(2)
            raise TimeoutError(f"No incident for {allowed_rules} within {timeout}s")

        def wait_terminal(inc_id: str, timeout: int = 180) -> dict:
            dl = time.monotonic() + timeout
            while time.monotonic() < dl:
                item = client.get(f"/api/v1/incidents/{inc_id}", headers=headers).json()
                if item["status"] in {"resolved", "escalated", "failed"}:
                    return item
                time.sleep(3)
            raise TimeoutError(f"Incident {inc_id} did not finish within {timeout}s")

        seen_ids: set[str] = set()

        # 4. Scenario: crash
        if "crash" in scenarios:
            log_info("Running scenario: crash")
            if args.env == "docker":
                run_cmd(["docker", "kill", "payments-api"])
            elif args.env == "k8s":
                run_cmd(["kubectl", "-n", "client-demo", "delete", "pod", "-l", "app.kubernetes.io/name=payments-api", "--grace-period=0", "--force"])

            inc, det_s = wait_new_incident(seen_ids, {"target_down", "crash_loop", "not_ready"}, timeout=75)
            seen_ids.add(inc["id"])
            final = wait_terminal(inc["id"], timeout=180)
            assert final["status"] == "resolved", f"Expected resolved, got {final}"
            assert final["diagnosis"] and final["judge"]["verdict"] == "APPROVE", final
            assert any(h["phase"] == "pre_heal" for h in final["hooks"]), final["hooks"]
            assert any(h["phase"] == "post_heal" for h in final["hooks"]), final["hooks"]
            assert final["verification"]["status"] == "passed", final["verification"]
            assert final["executed_action"] == "restart_service", final
            if args.env == "docker":
                assert final["executor"] == "agent:docker"
                info = docker_inspect("payments-api")
                assert info["State"]["Running"] is True
                wait_http_ok("http://127.0.0.1:8080/health", timeout=20)
            if not llm_enabled:
                assert final["diagnosis"]["source"] == "rule_fallback"
            log_pass(f"Scenario crash resolved in {final.get('time_to_heal_seconds')}s (detect={det_s}s)")
            summary.append({
                "scenario": "crash",
                "detect_s": det_s,
                "heal_s": final.get("time_to_heal_seconds"),
                "action": final["executed_action"],
                "model": final["diagnosis"].get("model_used") or final["diagnosis"]["source"],
                "verified": final["verified"],
                "result": "PASS",
            })

        # 5. Scenario: leak + recurrence escalation
        if "leak" in scenarios and args.env == "docker":
            if "crash" in scenarios and summary:
                # Respect the 90s per-workload mutation cooldown after crash remediation.
                last_heal = final.get("healed_at")
                if last_heal:
                    healed_ts = datetime.fromisoformat(last_heal.replace("Z", "+00:00")).timestamp()
                    wait_s = max(0.0, 92.0 - (time.time() - healed_ts))
                    if wait_s > 0:
                        log_info(f"Waiting {wait_s:.0f}s for workload mutation cooldown before leak scenario")
                        time.sleep(wait_s)
            log_info("Running scenario: leak (OOM #1)")
            before_limit = docker_inspect("payments-api")["HostConfig"]["Memory"]
            proc = subprocess.Popen(
                [sys.executable, str(SAMPLE_DIR / "loadgen.py"), "--mode", "export-heavy", "--duration", "240"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                dl = time.monotonic() + 240
                oom_seen = False
                while time.monotonic() < dl:
                    st = docker_inspect("payments-api")["State"]
                    if st.get("OOMKilled") or not st.get("Running"):
                        oom_seen = True
                        break
                    time.sleep(1)
                assert oom_seen, "payments-api did not hit OOM within 4 minutes"
            finally:
                proc.terminate()
                proc.wait(timeout=5)

            inc, det_s = wait_new_incident(seen_ids, {"oom_killed", "high_memory"}, timeout=75)
            seen_ids.add(inc["id"])
            final = wait_terminal(inc["id"], timeout=180)
            assert final["status"] == "resolved", f"Expected leak #1 resolved, got {final}"
            assert final["executed_action"] == "increase_memory_limit", final
            assert "memory" in final["diagnosis"]["root_cause"].lower() or "oom" in final["diagnosis"]["root_cause"].lower()
            after_limit = docker_inspect("payments-api")["HostConfig"]["Memory"]
            assert after_limit > before_limit and after_limit <= 1024**3, (before_limit, after_limit)
            wait_http_ok("http://127.0.0.1:8080/health", timeout=20)
            log_pass(f"Scenario leak #1 resolved ({before_limit // 1024**2}Mi -> {after_limit // 1024**2}Mi)")
            summary.append({
                "scenario": "leak_1",
                "detect_s": det_s,
                "heal_s": final.get("time_to_heal_seconds"),
                "action": final["executed_action"],
                "model": final["diagnosis"].get("model_used") or final["diagnosis"]["source"],
                "verified": final["verified"],
                "result": "PASS",
            })

            # Trigger recurrence (#2)
            log_info("Running scenario: leak (OOM #2 recurrence check)")
            proc2 = subprocess.Popen(
                [sys.executable, str(SAMPLE_DIR / "loadgen.py"), "--mode", "export-heavy", "--duration", "240"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                dl = time.monotonic() + 240
                while time.monotonic() < dl:
                    st = docker_inspect("payments-api")["State"]
                    if st.get("OOMKilled") or not st.get("Running"):
                        break
                    time.sleep(1)
            finally:
                proc2.terminate()
                proc2.wait(timeout=5)

            inc2, det2_s = wait_new_incident(seen_ids, {"oom_killed", "high_memory"}, timeout=75)
            seen_ids.add(inc2["id"])
            final2 = wait_terminal(inc2["id"], timeout=120)
            assert final2["status"] == "escalated", f"Expected recurrence escalated, got {final2}"
            assert final2["executed_action"] is None, final2
            assert "recur" in (final2.get("outcome_reason") or "").lower() or "recur" in final2["diagnosis"]["root_cause"].lower()
            assert docker_inspect("payments-api")["HostConfig"]["Memory"] == after_limit
            log_pass("Scenario leak #2 escalated on recurrence without raising memory limit again")
            summary.append({
                "scenario": "leak_recur",
                "detect_s": det2_s,
                "heal_s": None,
                "action": "escalate_to_dev",
                "model": final2["diagnosis"].get("model_used") or final2["diagnosis"]["source"],
                "verified": False,
                "result": "PASS",
            })

            # Restart payments-api externally so errors scenario has a running app
            run_cmd(["docker", "start", "payments-api"])
            wait_http_ok("http://127.0.0.1:8080/health", timeout=20)

        # 6. Scenario: errors
        if "errors" in scenarios:
            log_info("Running scenario: errors (bad-currency burst)")
            started_before = docker_inspect("payments-api")["State"]["StartedAt"] if args.env == "docker" else ""
            run_cmd([sys.executable, str(SAMPLE_DIR / "loadgen.py"), "--mode", "bad-currency", "--duration", "30", "--rps", "15"])
            inc, det_s = wait_new_incident(seen_ids, {"error_rate_high", "log_pattern"}, timeout=75)
            seen_ids.add(inc["id"])
            final = wait_terminal(inc["id"], timeout=120)
            assert final["status"] == "escalated", f"Expected escalated, got {final}"
            assert final["diagnosis"]["action_type"] == "escalate_to_dev", final
            assert final["executed_action"] is None, final
            logs_blob = "\n".join(final["evidence"]["logs"])
            assert "traceback" in logs_blob.lower() or "keyerror" in logs_blob.lower(), logs_blob
            if args.env == "docker":
                assert docker_inspect("payments-api")["State"]["StartedAt"] == started_before
            log_pass("Scenario errors escalated with stack trace evidence and zero restarts")
            summary.append({
                "scenario": "errors",
                "detect_s": det_s,
                "heal_s": None,
                "action": "escalate_to_dev",
                "model": final["diagnosis"].get("model_used") or final["diagnosis"]["source"],
                "verified": False,
                "result": "PASS",
            })

        # 7. Negative checks
        assert client.post("/api/v1/simulate", headers=headers, json={}).status_code == 404
        t2 = client.post("/api/v1/tenants", json={"name": f"other-{run_id}"}).json()
        h2 = {"Authorization": f"Bearer {t2['admin_token']}"}
        try:
            assert client.get(f"/api/v1/apps/{app_id}", headers=h2).status_code == 404
            assert client.get("/api/v1/incidents", headers=h2).json() == []
            assert client.post("/ingest/v1/loki/push", headers={"Authorization": "Bearer ah_00000000_bad"}).status_code == 401
        finally:
            client.delete("/api/v1/tenant", headers=h2)
        log_pass("Negative checks: /simulate=404, cross-tenant=404, bad-ingest-token=401")

        print("\n=== Real Client E2E Summary ===")
        print(f"{'Scenario':<12} {'Detect(s)':<10} {'Heal(s)':<10} {'Action':<22} {'Model':<24} {'Verified':<9} {'Result'}")
        for row in summary:
            print(
                f"{row['scenario']:<12} {str(row['detect_s']):<10} {str(row['heal_s'] or '—'):<10} "
                f"{str(row['action']):<22} {str(row['model']):<24} {str(row['verified']):<9} {row['result']}"
            )
        return 0
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
