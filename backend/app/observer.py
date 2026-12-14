import asyncio
import logging
import re
from dataclasses import dataclass, field

from autoheal_agents.redact import redact_logs

from .config import Config
from .providers.base import Inventory, LogLine, Sample
from .providers.k8s import K8sProvider
from .schemas import Evidence, Incident, Severity, Signal, now

logger = logging.getLogger(__name__)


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

    async def still_fires(self, incident: Incident, inventory: Inventory) -> bool:
        rule = next((item for item in self.config.rules if item.id == incident.signal.rule_id), None)
        if rule is None:
            lines = await self.provider.logs({"namespace": incident.namespace}, now().timestamp() - self.config.log_window)
            return any(self.provider.match_log(inventory, line) == incident.target and self.matching_log(line.text) for line in lines)
        result = await self.provider.prom(self.rule_query(rule)) if rule.query else []
        return any(item.target == incident.target for item in self.candidates(rule, result, inventory))

    async def evidence_for(self, incident: Incident):
        start = now().timestamp() - self.config.log_window
        selector = {"namespace": incident.namespace}
        if incident.pod:
            selector["pod"] = incident.pod
        try:
            logs = await self.provider.logs(selector, start)
        except Exception as exc:
            logger.warning("Incident log fetch failed (%s)", type(exc).__name__)
            return
        if not incident.pod:
            logs = [line for line in logs if self.provider.match_log(self.inventory, line) == incident.target]
        if logs:
            incident.evidence.logs = redact_logs([line.text for line in logs])
            incident.evidence.matched_pattern = next((found[0] for line in logs if (found := self.matching_log(line.text))), None)
