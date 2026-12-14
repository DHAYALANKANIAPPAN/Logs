from backend.app.schemas import Incident, Signal
from backend.app.store import Store


def test_demo_reset_preserves_an_http_spike_latch_until_telemetry_clears(tmp_path):
    store = Store(tmp_path / "incidents.db")
    for rule in ("not_ready", "error_rate_high"):
        store.create(Incident(app="sample", namespace="demo", severity="HIGH", status="escalated",
                              signal=Signal(type="metric_threshold", rule_id=rule, matched="Test signal")))
    store.reset_demo({"demo/sample"})
    assert store.seen() == {("demo/sample", "error_rate_high")}
    assert len(store.list()) == 2
    store.release_cleared(set(), {"error_rate_high"})
    assert not store.seen()
    store.close()
