import asyncio
import logging
import re
from dataclasses import dataclass, field

from autoheal_agents.redact import redact_logs

from .config import Config
from .providers.base import Inventory, LogLine, Sample, Snapshot
from .providers.k8s import K8sProvider
from .schemas import AppView, Check, Evidence, Incident, Metrics, Pods, Severity, Signal, Verification, now, validate_safe_id

logger = logging.getLogger(__name__)


def render_query(template: str, tenant_id: str, app_name: str) -> str:
    tid = validate_safe_id(tenant_id, "tenant_id")
    aname = validate_safe_id(app_name, "app")
    return template.replace("{tenant_id}", tid).replace("{app}", aname)


@dataclass
class Detection:
    target: str
    signal: Signal
    severity: Severity
    pod: str | None = None
    container: str | None = None
    evidence: Evidence = field(default_factory=Evidence)

    @property
    def key(self) -> tuple[str, str]:
        return self.target, self.signal.rule_id


class Observer:
    discovery_interval = 15
    detection_interval = 10

    def __init__(self, config: Config, provider: K8sProvider):
        self.config = config
        self.provider = provider
        self.inventory = Inventory()
        self.patterns = [(re.compile(item.regex), item.severity) for item in config.patterns]
        self.first_seen: dict[tuple[str, str], float] = {}
        self.latest: set[tuple[str, str]] = set()
        self.refreshed = 0.0
        self.successful: set[str] = set()

    async def discover(self, force: bool = False):
        if force or now().timestamp() - self.refreshed >= self.discovery_interval:
            self.inventory = await self.provider.discover()
            self.refreshed = now().timestamp()
        return self.inventory

    def owner(self, sample: Sample, inventory: Inventory) -> str | None:
        return inventory.owners.get((sample.labels.get("namespace", ""), sample.labels.get("pod", "")))

    def matching_log(self, text: str):
        for pattern, severity in self.patterns:
            if match := pattern.search(text):
                return match.group(0)[:100], severity
        return None

    def rule_query(self, rule):
        threshold = self.config.thresholds.get(rule.id)
        if threshold is None:
            return rule.query
        window = rule.for_seconds
        return (f"min_over_time(({rule.query})[{window}s:{self.detection_interval}s]) > {threshold} "
                f"and on(namespace,pod) (time() - kube_pod_start_time >= {window})")

    def candidates(self, rule, result, inventory: Inventory) -> list[Detection]:
        if rule.query is None:
            return [Detection(app.id, Signal(type="metric_threshold", rule_id=rule.id,
                                             matched=f"{app.pods.ready}/{app.pods.total} available replicas"),
                              rule.severity)
                    for app in inventory.apps.values() if app.pods.ready < app.pods.total]
        by_app = {}
        for sample in result:
            if rule.id == "not_ready":
                namespace = sample.labels.get("namespace")
                target = next((app.id for app in inventory.apps.values()
                               if app.namespace == namespace and sample.labels.get(app.kind.lower()) == app.name), None)
            else:
                target = self.owner(sample, inventory)
            if not target:
                continue
            pod = sample.labels.get("pod") if rule.id != "not_ready" else None
            container = sample.labels.get("container") if pod else None
            item = Detection(target, Signal(type="metric_threshold", rule_id=rule.id, matched=rule.matched),
                             rule.severity, pod, container)
            metric = "signal_value"
            item.evidence.metrics[metric] = round(sample.value, 3)
            if target not in by_app or sample.value > by_app[target].evidence.metrics[metric]:
                by_app[target] = item
        return list(by_app.values())

    async def fresh_logs(self, inventory: Inventory) -> list[LogLine]:
        namespaces = sorted({app.namespace for app in inventory.apps.values()})
        if not namespaces:
            return []
        start = now().timestamp() - self.config.log_window
        results = await asyncio.gather(*(self.provider.logs({"namespace": ns}, start, limit=200) for ns in namespaces))
        return [line for result in results for line in result]

    def log_candidates(self, logs: list[LogLine], inventory: Inventory) -> list[Detection]:
        matches = {}
        for line in logs:
            target = self.provider.match_log(inventory, line)
            matched = self.matching_log(line.text)
            if target and matched and target not in matches:
                pattern, severity = matched
                matches[target] = Detection(
                    target, Signal(type="log_pattern", rule_id="log_pattern", matched=f"Recent log pattern: {pattern}"),
                    severity, line.pod, line.container, Evidence(matched_pattern=pattern),
                )
        return list(matches.values())

    async def scan(self) -> tuple[list[Detection], set[str]]:
        inventory = await self.discover()
        stamp = now().timestamp()
        rules = [rule for rule in self.config.rules if rule.query]
        names = [*self.config.measurements, *(rule.id for rule in rules), "logs"]
        calls = [*(self.provider.prom(query) for query in self.config.measurements.values()),
                 *(self.provider.prom(self.rule_query(rule)) for rule in rules), self.fresh_logs(inventory)]
        results = dict(zip(names, await asyncio.gather(*calls, return_exceptions=True), strict=True))
        for name, result in results.items():
            if isinstance(result, Exception):
                logger.warning("Telemetry query %s failed (%s)", name, type(result).__name__)

        for key in self.config.measurements:
            samples = results[key]
            if isinstance(samples, Exception):
                continue
            measurements: dict[str, float] = {}
            for sample in samples:
                target = self.owner(sample, inventory)
                if not target:
                    continue
                if key in {"restarts_1h", "error_rate_per_min"}:
                    measurements[target] = measurements.get(target, 0) + sample.value
                else:
                    measurements[target] = max(measurements.get(target, 0), sample.value)
            for app in inventory.apps.values():
                value = measurements.get(app.id)
                if key == "restarts_1h":
                    app.metrics.restarts_1h = round(value or 0)
                else:
                    setattr(app.metrics, key, round(value, 2) if value is not None else None)

        ready: list[Detection] = []
        active: set[tuple[str, str]] = set()
        successful: set[str] = set()
        for rule in self.config.rules:
            result = results.get(rule.id)
            if isinstance(result, Exception):
                continue
            successful.add(rule.id)
            for detection in self.candidates(rule, result, inventory):
                active.add(detection.key)
                first = self.first_seen.setdefault(detection.key, stamp)
                if rule.id in self.config.thresholds or stamp - first >= rule.for_seconds:
                    ready.append(detection)
        logs = results["logs"]
        if not isinstance(logs, Exception):
            successful.add("log_pattern")
            for item in self.log_candidates(logs, inventory):
                if any(target == item.target and rule != "log_pattern" for target, rule in active):
                    continue
                active.add(item.key)
                first = self.first_seen.setdefault(item.key, stamp)
                if stamp - first >= self.config.log_for:
                    ready.append(item)
        else:
            logs = []

        self.first_seen = {key: first for key, first in self.first_seen.items() if key in active or key[1] not in successful}
        self.latest = active | {key for key in self.latest if key[1] not in successful}
        self.successful = successful
        by_target: dict[str, list[LogLine]] = {}
        for line in logs:
            if target := self.provider.match_log(inventory, line):
                by_target.setdefault(target, []).append(line)
        for item in ready:
            item.evidence.metrics.update(inventory.apps[item.target].metrics.model_dump())
            matching = by_target.get(item.target, [])
            if item.pod:
                matching = sorted(matching, key=lambda line: line.pod == item.pod, reverse=True)
            item.evidence.logs = redact_logs([line.text for line in matching])
            if item.evidence.matched_pattern is None:
                item.evidence.matched_pattern = next((found[0] for line in matching if (found := self.matching_log(line.text))), None)
        priority = {"oom_killed": 0, "image_pull_backoff": 1, "crash_loop": 2, "not_ready": 3, "error_rate_high": 4}
        return sorted(ready, key=lambda item: (priority.get(item.signal.rule_id, 5), item.target)), successful

    async def scan_remote_app(
        self, app: AppView
    ) -> tuple[list[Detection], set[str], set[tuple[str, str]], Metrics, Pods]:
        tid = validate_safe_id(app.tenant_id, "tenant_id")
        aname = validate_safe_id(app.name, "app")
        stamp = now().timestamp()
        rules = self.config.env_rules.get(app.env_type, [])

        m_queries = {
            "up": render_query('autoheal_target_up{tenant_id="{tenant_id}",app="{app}"}', tid, aname),
            "cpu_pct": render_query('100 * autoheal_target_cpu_ratio{tenant_id="{tenant_id}",app="{app}"}', tid, aname),
            "mem_pct": render_query(
                '100 * autoheal_target_memory_bytes{tenant_id="{tenant_id}",app="{app}"} / '
                '(autoheal_target_memory_limit_bytes{tenant_id="{tenant_id}",app="{app}"} > 0)',
                tid, aname,
            ),
            "restarts_1h": render_query('increase(autoheal_target_restarts_total{tenant_id="{tenant_id}",app="{app}"}[1h])', tid, aname),
            "error_rate_per_min": render_query(
                '60 * sum(rate(http_requests_total{tenant_id="{tenant_id}",app="{app}",status=~"5.."}[1m]))',
                tid, aname,
            ),
        }
        prom_calls = {name: self.provider.prom(q) for name, q in m_queries.items()}
        for rule in rules:
            if rule.query:
                prom_calls[f"rule:{rule.id}"] = self.provider.prom(render_query(rule.query, tid, aname))
            if rule.log_query and hasattr(self.provider, "loki_instant"):
                prom_calls[f"logrule:{rule.id}"] = self.provider.loki_instant(render_query(rule.log_query, tid, aname))

        logs_call = self.provider.logs({"tenant_id": tid, "app": aname}, stamp - self.config.log_window, limit=200)
        keys = list(prom_calls.keys()) + ["logs"]
        vals = await asyncio.gather(*prom_calls.values(), logs_call, return_exceptions=True)
        res = dict(zip(keys, vals, strict=True))

        def _scalar(name: str) -> float | None:
            val = res.get(name)
            if isinstance(val, Exception) or not val:
                return None
            return max(s.value for s in val)

        up_val = _scalar("up")
        pods = Pods(ready=1 if (up_val or 0) >= 1 else 0, total=1 if up_val is not None else 0)
        metrics = Metrics(
            cpu_pct=round(v, 2) if (v := _scalar("cpu_pct")) is not None else None,
            mem_pct=round(v, 2) if (v := _scalar("mem_pct")) is not None else None,
            restarts_1h=round(_scalar("restarts_1h") or 0),
            error_rate_per_min=round(v, 2) if (v := _scalar("error_rate_per_min")) is not None else None,
        )

        active: set[tuple[str, str]] = set()
        ready: list[Detection] = []
        successful: set[str] = set()

        for rule in rules:
            p_res = res.get(f"rule:{rule.id}")
            l_res = res.get(f"logrule:{rule.id}")
            fired = False
            signal_val: float | None = None
            rule_ok = False
            if rule.query and p_res is not None and not isinstance(p_res, Exception):
                rule_ok = True
                if p_res:
                    fired = True
                    signal_val = max(s.value for s in p_res)
            if rule.log_query and l_res is not None and not isinstance(l_res, Exception):
                rule_ok = True
                if float(l_res) >= 5.0:
                    fired = True
                    signal_val = float(l_res)
            if not rule_ok:
                continue
            successful.add(rule.id)
            key = (app.id, rule.id)
            if fired:
                active.add(key)
                first = self.first_seen.setdefault(key, stamp)
                if stamp - first >= rule.for_seconds:
                    det = Detection(
                        target=app.id,
                        signal=Signal(type="metric_threshold", rule_id=rule.id, matched=rule.matched),
                        severity=rule.severity,
                    )
                    if signal_val is not None:
                        det.evidence.metrics["signal_value"] = round(signal_val, 3)
                    ready.append(det)

        successful.add("connector_offline")
        if app.connector.last_seen and (stamp - app.connector.last_seen.timestamp()) > 60:
            key = (app.id, "connector_offline")
            active.add(key)
            self.first_seen.setdefault(key, stamp)
            ready.append(
                Detection(
                    target=app.id,
                    signal=Signal(
                        type="metric_threshold",
                        rule_id="connector_offline",
                        matched="No connector heartbeat received for over 60 seconds",
                    ),
                    severity="WARNING",
                )
            )

        logs = res["logs"]
        if not isinstance(logs, Exception):
            successful.add("log_pattern")
            matched_line = next((line for line in logs if self.matching_log(line.text)), None)
            if matched_line and not any(t == app.id and r != "log_pattern" for t, r in active):
                pattern, sev = self.matching_log(matched_line.text)
                key = (app.id, "log_pattern")
                active.add(key)
                first = self.first_seen.setdefault(key, stamp)
                if stamp - first >= self.config.log_for:
                    ready.append(
                        Detection(
                            target=app.id,
                            signal=Signal(
                                type="log_pattern",
                                rule_id="log_pattern",
                                matched=f"Recent log pattern: {pattern}",
                            ),
                            severity=sev,
                            evidence=Evidence(matched_pattern=pattern),
                        )
                    )
        else:
            logs = []

        # Prune cleared first_seen entries for this app
        for key in list(self.first_seen):
            if key[0] == app.id and key not in active and key[1] in successful:
                self.first_seen.pop(key, None)

        for item in ready:
            item.evidence.metrics.update(metrics.model_dump())
            item.evidence.logs = redact_logs([line.text for line in logs])
            if item.evidence.matched_pattern is None and logs:
                item.evidence.matched_pattern = next(
                    (found[0] for line in logs if (found := self.matching_log(line.text))), None
                )

        priority = {
            "oom_killed": 0,
            "crash_loop": 1,
            "target_down": 2,
            "error_rate_high": 3,
            "high_memory": 4,
            "high_cpu": 5,
            "log_pattern": 6,
            "connector_offline": 7,
        }
        return sorted(ready, key=lambda item: priority.get(item.signal.rule_id, 8)), successful, active, metrics, pods

    async def still_fires(self, incident: Incident, inventory: Inventory) -> bool:
        if incident.env_type != "kubernetes":
            return await self.still_fires_remote(incident)
        workload = incident.kubernetes_key
        rule = next((item for item in self.config.env_rules.get("kubernetes", []) if item.id == incident.signal.rule_id), None)
        if rule is None:
            lines = await self.provider.logs({"namespace": incident.kubernetes_target().namespace}, now().timestamp() - self.config.log_window)
            return any(self.provider.match_log(inventory, line) == workload and self.matching_log(line.text) for line in lines)
        result = await self.provider.prom(self.rule_query(rule)) if rule.query else []
        return any(item.target == workload for item in self.candidates(rule, result, inventory))

    async def still_fires_remote(self, incident: Incident) -> bool:
        tid = validate_safe_id(incident.tenant_id, "tenant_id")
        aname = validate_safe_id(incident.app, "app")
        rules = self.config.env_rules.get(incident.env_type, [])
        rule = next((item for item in rules if item.id == incident.signal.rule_id), None)
        if rule is None:
            lines = await self.provider.logs({"tenant_id": tid, "app": aname}, now().timestamp() - self.config.log_window)
            return any(self.matching_log(line.text) for line in lines)
        if rule.query and await self.provider.prom(render_query(rule.query, tid, aname)):
            return True
        if rule.log_query and hasattr(self.provider, "loki_instant"):
            if await self.provider.loki_instant(render_query(rule.log_query, tid, aname)) >= 5.0:
                return True
        return False

    async def verify_remote(self, incident: Incident, before: Snapshot, base: float, remediator) -> Verification:
        tid = validate_safe_id(incident.tenant_id, "tenant_id")
        aname = validate_safe_id(incident.app, "app")
        live_res, logs_res, app_up_res = await asyncio.gather(
            remediator.snapshot(incident),
            self.provider.logs({"tenant_id": tid, "app": aname}, base, limit=200),
            self.provider.prom(render_query('up{tenant_id="{tenant_id}",app="{app}",job="app-metrics"}', tid, aname)),
            return_exceptions=True,
        )
        checks: list[Check] = []
        if isinstance(live_res, Exception):
            checks.append(Check(name="target_up", passed=False, detail="Target metrics unavailable from Prometheus."))
            checks.append(Check(name="new_restarts", passed=False, detail="Could not read restart counters."))
        else:
            checks.append(
                Check(
                    name="target_up",
                    passed=live_res.available >= 1,
                    detail=f"autoheal_target_up={live_res.available}",
                )
            )
            before_restarts = before.restarts.get("app", 0)
            after_restarts = live_res.restarts.get("app", 0)
            # In-place restart/start increments restart counter once for the remediation itself.
            allowed_bump = 1 if incident.executed_action in {"restart_service", "increase_memory_limit"} else 0
            extra = max(0, after_restarts - (before_restarts + allowed_bump))
            checks.append(Check(name="new_restarts", passed=extra == 0, detail=f"{extra} unexpected restarts after heal."))

        try:
            fires = await self.still_fires_remote(incident)
            checks.append(
                Check(
                    name="original_rule",
                    passed=not fires,
                    detail="The original rule still matches." if fires else "The original rule has cleared.",
                )
            )
        except Exception:
            checks.append(Check(name="original_rule", passed=False, detail="The original rule could not be re-evaluated."))

        if isinstance(logs_res, Exception):
            checks.append(Check(name="error_logs", passed=False, detail="Could not verify post-heal logs."))
        else:
            errors = sum(1 for line in logs_res if self.matching_log(line.text))
            checks.append(Check(name="error_logs", passed=errors == 0, detail=f"{errors} new error patterns in logs."))

        if not isinstance(app_up_res, Exception) and app_up_res:
            healthy = max(s.value for s in app_up_res) >= 1
            checks.append(Check(name="app_health", passed=healthy, detail="App /metrics endpoint is reachable." if healthy else "App /metrics endpoint down."))

        return Verification(
            status="passed" if all(c.passed for c in checks) else "failed",
            attempt=incident.action_attempts,
            checked_at=now(),
            checks=checks,
        )

    async def evidence_for(self, incident: Incident):
        start = now().timestamp() - self.config.log_window
        if incident.env_type != "kubernetes":
            selector = {
                "tenant_id": validate_safe_id(incident.tenant_id, "tenant_id"),
                "app": validate_safe_id(incident.app, "app"),
            }
        else:
            selector = {"namespace": incident.kubernetes_target().namespace}
            if incident.pod:
                selector["pod"] = incident.pod
        try:
            logs = await self.provider.logs(selector, start)
        except Exception as exc:
            logger.warning("Incident log fetch failed (%s)", type(exc).__name__)
            return
        if incident.env_type == "kubernetes" and not incident.pod:
            logs = [line for line in logs if self.provider.match_log(self.inventory, line) == incident.kubernetes_key]
        if logs:
            incident.evidence.logs = redact_logs([line.text for line in logs])
            incident.evidence.matched_pattern = next((found[0] for line in logs if (found := self.matching_log(line.text))), None)
