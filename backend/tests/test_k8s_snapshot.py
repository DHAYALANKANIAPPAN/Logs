import json
from datetime import UTC, datetime, timedelta

import httpx

from backend.app.config import Config
from backend.app.providers import k8s
from backend.app.schemas import Incident, Signal


async def test_snapshot_uses_progressing_update_time_for_reused_replicaset(monkeypatch):
    old_ts = (datetime.now(UTC) - timedelta(hours=3)).isoformat().replace("+00:00", "Z")
    recent_ts = (datetime.now(UTC) - timedelta(seconds=20)).isoformat().replace("+00:00", "Z")
    deployment = {
        "metadata": {"uid": "dep-1", "resourceVersion": "10", "annotations": {"deployment.kubernetes.io/revision": "32"}},
        "spec": {"replicas": 2, "template": {"spec": {"containers": [{"name": "podinfo", "image": "busybox:1.37.0"}]}}},
        "status": {
            "availableReplicas": 1,
            "conditions": [{"type": "Progressing", "lastUpdateTime": recent_ts}],
        },
    }
    replicasets = {
        "items": [
            {
                "metadata": {
                    "uid": "rs-prev",
                    "creationTimestamp": old_ts,
                    "ownerReferences": [{"controller": True, "uid": "dep-1"}],
                    "annotations": {"deployment.kubernetes.io/revision": "31"},
                },
                "spec": {"template": {"spec": {"containers": [{"name": "podinfo", "image": "ghcr.io/stefanprodan/podinfo:6.9.2"}]}}},
            },
            {
                "metadata": {
                    "uid": "rs-cur",
                    "creationTimestamp": old_ts,
                    "ownerReferences": [{"controller": True, "uid": "dep-1"}],
                    "annotations": {"deployment.kubernetes.io/revision": "32"},
                },
                "spec": {"template": {"spec": {"containers": [{"name": "podinfo", "image": "busybox:1.37.0"}]}}},
            },
        ]
    }
    responses = {
        ("get", "deployment"): json.dumps(deployment),
        ("get", "replicasets"): json.dumps(replicasets),
        ("get", "pods"): json.dumps({"items": []}),
    }

    async def fake_kubectl(*args, **_kwargs):
        return responses[(args[2], args[3])]

    monkeypatch.setattr(k8s, "kubectl", fake_kubectl)
    incident = Incident(app="podinfo", namespace="demo", severity="CRITICAL",
                        signal=Signal(type="metric_threshold", rule_id="crash_loop", matched="test"))
    async with httpx.AsyncClient() as http:
        snap = await k8s.K8sProvider(Config(), http).snapshot(incident)
    assert snap.previous_revision == 31
    assert snap.previous_image == "ghcr.io/stefanprodan/podinfo:6.9.2"
    assert snap.rollout_age < 60
