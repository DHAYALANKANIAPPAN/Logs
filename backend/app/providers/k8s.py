import asyncio
import json
import math
import os
import re
import subprocess
from datetime import datetime

import httpx

from ..config import ROOT, Config
from ..schemas import App, Incident, Kind, Pods, now
from .base import Inventory, LogLine, Plan, Sample, Snapshot

NAME = re.compile(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?")
POD_SUFFIX = re.compile(r"^(.+)-[a-z0-9]{8,10}-[a-z0-9]{5}$")
REVISION = "deployment.kubernetes.io/revision"
WORKLOAD_METRICS: dict[Kind, tuple[str, str, str]] = {
    "Deployment": ("deployment", "kube_deployment_spec_replicas", "kube_deployment_status_replicas_available"),
    "StatefulSet": ("statefulset", "kube_statefulset_replicas", "kube_statefulset_status_replicas_ready"),
    "DaemonSet": ("daemonset", "kube_daemonset_status_desired_number_scheduled", "kube_daemonset_status_number_available"),
}


def valid_name(value: str | None) -> bool:
    return value is not None and len(value) <= 63 and NAME.fullmatch(value) is not None


def require_name(value: str | None) -> str:
    if not valid_name(value):
        raise ValueError("Kubernetes name must be a valid DNS label")
    assert value is not None
    return value


class KubeError(RuntimeError):
    pass


def _kubectl_env() -> dict[str, str]:
    env = os.environ.copy()
    local_bin = str(ROOT / ".local/bin")
    path = env.get("PATH", "")
    if local_bin not in path.split(os.pathsep):
        env["PATH"] = f"{local_bin}{os.pathsep}{path}" if path else local_bin
    local_kubeconfig = ROOT / ".local/kubeconfig"
    if not env.get("KUBECONFIG") and local_kubeconfig.is_file():
        env["KUBECONFIG"] = str(local_kubeconfig)
    return env


async def kubectl(*args: str, timeout: float = 12, stdin: str | None = None) -> str:
    argv = ["kubectl", "--request-timeout=10s", *args]
    env = _kubectl_env()

    def run():
        try:
            result = subprocess.run(argv, input=stdin, text=True, capture_output=True, shell=False,
                                    check=True, timeout=timeout, env=env)
        except subprocess.CalledProcessError as exc:
            raise KubeError(exc.stderr.strip()[:500] or f"kubectl exited {exc.returncode}") from None
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise KubeError(f"kubectl could not complete ({type(exc).__name__})") from None
        return result.stdout.strip()

    return await asyncio.to_thread(run)


def resource_version(item: dict) -> str | None:
    return item["metadata"].get("resourceVersion")


def containers(template: dict) -> dict[str, dict]:
    return {item["name"]: item for item in template["spec"]["containers"]}


def image(container_map: dict, preferred: str | None) -> str | None:
    item = container_map.get(preferred) or next(iter(container_map.values()), None)
    return item.get("image") if item else None


def owners(item: dict, uid: str) -> bool:
    return any(ref.get("controller") and ref.get("uid") == uid for ref in item["metadata"].get("ownerReferences", []))


class K8sProvider:
    def __init__(self, config: Config, http: httpx.AsyncClient):
        self.config = config
        self.http = http
        self.labels: set[str] = set()

    async def prom(self, query: str, timestamp: float | None = None) -> list[Sample]:
        params: dict[str, str | float] = {"query": query}
        if timestamp is not None:
            params["time"] = timestamp
        response = await self.http.get(f"{self.config.prometheus}/api/v1/query", params=params)
        response.raise_for_status()
        payload = response.json()
        if payload.get("status") != "success" or payload["data"]["resultType"] != "vector":
            raise ValueError("Prometheus did not return an instant vector")
        return [Sample(item["metric"], value) for item in payload["data"]["result"]
                if math.isfinite(value := float(item["value"][1]))]

    async def init_labels(self):
        response = await self.http.get(f"{self.config.loki}/loki/api/v1/labels")
        response.raise_for_status()
        self.labels = set(response.json()["data"])

    async def logs(self, selector: dict[str, str], start: float, end: float | None = None,
                   limit: int = 100, pattern: str | None = None) -> list[LogLine]:
        if "namespace" in selector and self.labels and not {"namespace", "pod"}.issubset(self.labels):
            raise ValueError("Loki needs namespace and pod labels for workload correlation")
        matchers = ",".join(f"{key}={json.dumps(value)}" for key, value in selector.items())
        query = "{" + matchers + "}"
        if pattern is not None:
            query += " |~ " + json.dumps(pattern)
        end = end if end is not None else now().timestamp()
        response = await self.http.get(f"{self.config.loki}/loki/api/v1/query_range", params={
            "query": query, "start": str(int(start * 1e9)), "end": str(int(end * 1e9)), "limit": limit,
        })
        response.raise_for_status()
        result = []
        for stream in response.json()["data"]["result"]:
            labels = stream["stream"]
            ns = labels.get("namespace") or labels.get("tenant_id")
            pod = labels.get("pod") or labels.get("app")
            if not ns or not pod:
                continue
            result.extend(LogLine(ns, pod, labels.get("container") or labels.get("app"), int(ts) / 1e9, line)
                          for ts, line in stream["values"])
        return sorted(result, key=lambda line: line.ts, reverse=True)

    async def loki_instant(self, query: str) -> float:
        response = await self.http.get(
            f"{self.config.loki}/loki/api/v1/query",
            params={"query": query},
        )
        response.raise_for_status()
        payload = response.json()
        results = payload.get("data", {}).get("result", [])
        if not results:
            return 0.0
        return sum(float(item["value"][1]) for item in results if item.get("value"))

    async def discover(self) -> Inventory:
        queries = [metric for _, desired, ready in WORKLOAD_METRICS.values() for metric in (desired, ready)]
        pod_owner = 'kube_pod_owner{owner_is_controller="true"}'
        set_owner = 'kube_replicaset_owner{owner_is_controller="true"}'
        queries.extend((pod_owner, set_owner, 'kube_pod_info'))
        results = dict(zip(queries, await asyncio.gather(*(self.prom(query) for query in queries)), strict=True))
        inventory = Inventory()
        known: dict[tuple[str, Kind, str], str] = {}
        for kind, (field, desired, ready) in WORKLOAD_METRICS.items():
            availability = {(row.labels["namespace"], row.labels[field]): int(row.value)
                            for row in results[ready] if "namespace" in row.labels and field in row.labels}
            for row in results[desired]:
                namespace, name = row.labels.get("namespace"), row.labels.get(field)
                if not namespace or not name:
                    continue
                restricted = namespace in self.config.policy.namespace_denylist
                if restricted and not self.config.policy.show_system_apps:
                    continue
                app_id = f"{namespace}/{name}"
                if app_id in inventory.apps:
                    app_id += f"#{kind}"
                ready_count = availability.get((namespace, name), 0)
                count = int(row.value)
                inventory.apps[app_id] = App(
                    id=app_id, name=name, namespace=namespace, kind=kind,
                    read_only=restricted or kind != "Deployment" or not valid_name(name) or not valid_name(namespace),
                    status="healthy" if ready_count >= count else "degraded",
                    pods=Pods(ready=ready_count, total=count),
                )
                known[(namespace, kind, name)] = app_id
        sets = {(row.labels["namespace"], row.labels["replicaset"]): row.labels["owner_name"]
                for row in results[set_owner] if row.labels.get("owner_kind") == "Deployment"
                and all(key in row.labels for key in ("namespace", "replicaset", "owner_name"))
                and row.value == 1}
        inventory.replica_sets = set(sets)
        inventory.pods = {(row.labels['namespace'], row.labels['pod']) for row in results['kube_pod_info']
                          if 'namespace' in row.labels and 'pod' in row.labels}
        for row in results[pod_owner]:
            data = row.labels
            namespace, pod, kind, name = (data.get(key) for key in ("namespace", "pod", "owner_kind", "owner_name"))
            if not namespace or not pod or not name or row.value != 1:
                continue
            if kind == "ReplicaSet":
                kind, name = "Deployment", sets.get((namespace, name), "")
            if target := known.get((namespace, kind, name)):
                inventory.owners[(namespace, pod)] = target
        return inventory

    def match_log(self, inventory: Inventory, line: LogLine) -> str | None:
        target = inventory.owners.get((line.namespace, line.pod))
        if target:
            return target
        if (line.namespace, line.pod) in inventory.pods and (match := POD_SUFFIX.fullmatch(line.pod)):
            candidate = f"{line.namespace}/{match.group(1)}"
            replica_set = line.pod.rsplit("-", 1)[0]
            if candidate in inventory.apps and (line.namespace, replica_set) in inventory.replica_sets:
                return candidate
        return None

    async def snapshot(self, incident: Incident) -> Snapshot:
        target = incident.kubernetes_target()
        namespace, name = require_name(target.namespace), require_name(target.workload)
        raw = await kubectl("-n", namespace, "get", "deployment", name, "-o", "json")
        deployment = json.loads(raw)
        listing, pod_list = await asyncio.gather(
            kubectl("-n", namespace, "get", "replicasets", "-o", "json"),
            kubectl("-n", namespace, "get", "pods", "-o", "json"),
        )
        uid = deployment["metadata"]["uid"]
        replica_sets = [item for item in json.loads(listing)["items"] if owners(item, uid)]
        annotations = deployment["metadata"].get("annotations", {})
        current_revision = int(annotations.get(REVISION, "0"))
        revisions = {int(item["metadata"].get("annotations", {}).get(REVISION, "0")): item for item in replica_sets}
        previous_revision = max((rev for rev in revisions if 0 < rev < current_revision), default=None)
        preferred = incident.container
        current = containers(deployment["spec"]["template"])
        previous = image(containers(revisions[previous_revision]["spec"]["template"]), preferred) if previous_revision else None
        active = revisions.get(current_revision, deployment)
        timestamps = [datetime.fromisoformat(active["metadata"]["creationTimestamp"])]
        for condition in deployment.get("status", {}).get("conditions", []):
            if condition.get("type") == "Progressing" and condition.get("lastUpdateTime"):
                timestamps.append(datetime.fromisoformat(condition["lastUpdateTime"]))
        age = max(0, int((now() - max(timestamps)).total_seconds()))
        set_ids = {item["metadata"]["uid"] for item in replica_sets}
        pods: set[str] = set()
        restarts: dict[str, int] = {}
        for pod in json.loads(pod_list)["items"]:
            if pod["metadata"].get("deletionTimestamp") or not any(
                ref.get("controller") and ref.get("uid") in set_ids for ref in pod["metadata"].get("ownerReferences", [])
            ):
                continue
            pods.add(pod["metadata"]["name"])
            for item in pod["status"].get("containerStatuses", []):
                restarts[f"{pod['metadata']['uid']}/{item['name']}"] = item["restartCount"]
        return Snapshot(
            revision=current_revision, previous_revision=previous_revision, rollout_age=age,
            current_image=image(current, preferred), previous_image=previous,
            desired=deployment["spec"].get("replicas", 1), available=deployment["status"].get("availableReplicas", 0),
            containers=current, restarts=restarts, pods=pods, resource_version=resource_version(deployment),
        )

    async def apply(self, incident: Incident, plan: Plan, dry_run: bool = False) -> str:
        return await apply_plan(incident, plan, dry_run)


async def apply_plan(incident: Incident, plan: Plan, dry_run: bool = False) -> str:
    registered = incident.kubernetes_target()
    namespace, name = require_name(registered.namespace), require_name(registered.workload)
    target = f"deployment/{name}"
    match plan.action:
        case "restart_service":
            args = ("rollout", "restart", target)
        case "rollback":
            if plan.revision is None or plan.revision < 1:
                raise ValueError("Rollback requires a previous revision")
            args = ("rollout", "undo", target, f"--to-revision={plan.revision}")
        case "scale_up":
            if plan.replicas is None or plan.replicas < 2:
                raise ValueError("Scale-up requires an explicit replica count")
            args = ("scale", target, f"--replicas={plan.replicas}", f"--current-replicas={plan.replicas - 1}")
        case "increase_memory_limit":
            if not plan.memory_limit or not re.fullmatch(r"[1-9][0-9]*Mi", plan.memory_limit):
                raise ValueError("Memory mutation requires a validated MiB limit")
            args = ("set", "resources", target, "-c", require_name(plan.container),
                    f"--limits=memory={plan.memory_limit}")
        case _:
            raise ValueError("Unknown Kubernetes mutation")
    command = ("-n", namespace, *args)
    if dry_run:
        return "Dry run: kubectl " + " ".join(command)
    result = await kubectl(*command)
    wait = ["kubectl", "-n", namespace, "rollout", "status", target, "--timeout=25s"]
    # A rollout timeout can still be followed by successful verification.
    await asyncio.to_thread(subprocess.run, wait, shell=False, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=30, check=False)
    return result
