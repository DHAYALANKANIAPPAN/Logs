from backend.app.config import Config
from backend.app.observer import Observer
from backend.app.providers.base import Inventory, LogLine, Sample
from backend.app.schemas import App, Pods


class FakeProvider:
    def __init__(self, active_crash: bool):
        self.active_crash = active_crash
        self.inventory = Inventory(
            apps={
                "demo/podinfo": App(
                    id="demo/podinfo",
                    name="podinfo",
                    namespace="demo",
                    pods=Pods(ready=1 if active_crash else 2, total=2),
                )
            },
            owners={("demo", "podinfo-abc"): "demo/podinfo"},
        )

    async def discover(self):
        return self.inventory

    async def prom(self, query: str):
        if self.active_crash and "CrashLoopBackOff" in query:
            return [Sample({"namespace": "demo", "pod": "podinfo-abc", "container": "podinfo"}, 1.0)]
        return []

    async def logs(self, selector: dict[str, str], start: float, limit: int = 200):
        return [LogLine("demo", "podinfo-abc", "podinfo", start + 1, "FATAL: missing DATABASE_URL")]

    def match_log(self, inventory: Inventory, line: LogLine):
        return inventory.owners.get((line.namespace, line.pod))


async def test_log_pattern_suppressed_when_crash_loop_active():
    config = Config()
    config.log_for = 0
    observer = Observer(config, FakeProvider(active_crash=True))
    detections, successful = await observer.scan()
    assert "crash_loop" in successful and "log_pattern" in successful
    assert [d.signal.rule_id for d in detections] == ["crash_loop"]


async def test_log_pattern_fires_when_no_other_rule_active():
    config = Config()
    config.log_for = 0
    observer = Observer(config, FakeProvider(active_crash=False))
    detections, _ = await observer.scan()
    assert [d.signal.rule_id for d in detections] == ["log_pattern"]
