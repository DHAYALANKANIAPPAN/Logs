from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .schemas import TERMINAL, Incident, Step, now


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS incidents (
                id TEXT PRIMARY KEY,
                target TEXT NOT NULL,
                app TEXT NOT NULL,
                rule TEXT NOT NULL,
                status TEXT NOT NULL,
                detected_at TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS incident_time ON incidents(detected_at DESC);
            CREATE INDEX IF NOT EXISTS incident_app ON incidents(app);
            CREATE INDEX IF NOT EXISTS incident_status ON incidents(status);
            CREATE UNIQUE INDEX IF NOT EXISTS incident_open ON incidents(target, rule)
                WHERE status NOT IN ('resolved', 'escalated', 'failed');
            CREATE TABLE IF NOT EXISTS observed_signals (
                target TEXT NOT NULL, rule TEXT NOT NULL, PRIMARY KEY(target, rule)
            );
            CREATE TABLE IF NOT EXISTS heal_attempts (
                target TEXT NOT NULL, ts TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS heal_budget ON heal_attempts(target, ts);
        """)

    def close(self):
        self.db.close()

    def get(self, incident_id: str) -> Incident | None:
        row = self.db.execute("SELECT payload FROM incidents WHERE id=?", (incident_id,)).fetchone()
        return Incident.model_validate_json(row[0]) if row else None

    def list(self, status: str | None = None, app: str | None = None) -> list[Incident]:
        rows = self.db.execute(
            """SELECT payload FROM incidents
            WHERE (? IS NULL OR status = ?) AND (? IS NULL OR app = ? OR target = ?)
            ORDER BY detected_at DESC""",
            (status, status, app, app, app),
        )
        return [Incident.model_validate_json(row[0]) for row in rows]

    def seen(self) -> set[tuple[str, str]]:
        return set(self.db.execute("SELECT target, rule FROM observed_signals"))

    def release_cleared(self, observed: set[tuple[str, str]], rules: set[str]):
        cleared = [(target, rule) for target, rule in self.seen() - observed if rule in rules]
        with self.db:
            self.db.executemany("DELETE FROM observed_signals WHERE target=? AND rule=?", cleared)

    @staticmethod
    def _key(incident: Incident):
        return incident.target, incident.signal.rule_id

    def create(self, incident: Incident) -> bool:
        try:
            with self.db:
                self.db.execute("INSERT INTO observed_signals VALUES (?, ?)", self._key(incident))
                self.db.execute(
                    "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (incident.id, incident.target, incident.app, incident.signal.rule_id, incident.status,
                     incident.detected_at.isoformat(), incident.model_dump_json()),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def save(self, incident: Incident):
        with self.db:
            self.db.execute(
                "UPDATE incidents SET status=?,payload=? WHERE id=?",
                (incident.status, incident.model_dump_json(), incident.id),
            )

    def advance(self, incident: Incident, step: Step):
        incident.healing_steps.append(step)
        self.save(incident)

    def recent_attempts(self, target: str) -> list[float]:
        since = (now() - timedelta(hours=1)).isoformat()
        result = self.db.execute(
            "SELECT ts FROM heal_attempts WHERE target=? AND ts>=? ORDER BY ts DESC", (target, since),
        )
        return [datetime.fromisoformat(ts).timestamp() for ts, in result]

    def reserve(self, incident: Incident):
        incident.action_attempts += 1
        with self.db:
            self.db.execute("INSERT INTO heal_attempts VALUES (?, ?)", (incident.target, now().isoformat()))
            self.db.execute(
                "UPDATE incidents SET status=?,payload=? WHERE id=?",
                (incident.status, incident.model_dump_json(), incident.id),
            )

    def reconcile_startup(self):
        for item in self.list():
            if item.status not in TERMINAL | {"detected", "awaiting_approval"}:
                self.finish(item, "escalated", "interrupted", "Backend restarted during processing. Inspect the workload before retrying.")

    def finish(self, item: Incident, status, resolution: str, reason: str):
        item.status = status
        item.resolution = resolution
        item.outcome_reason = reason
        item.resolved_at = now()
        if item.verified:
            item.time_to_heal_seconds = round((item.resolved_at - item.detected_at).total_seconds(), 2)
        self.advance(item, Step(step="Incident resolved" if status == "resolved" else "Incident escalated",
                                stage="resolved" if status == "resolved" else None,
                                status="done" if status == "resolved" else "failed", detail=reason))

    def reset_demo(self, targets: set[str]):
        for item in self.list():
            if item.target in targets and item.status not in TERMINAL:
                self.finish(item, "resolved", "demo_reset", "Operator restored the demo baseline.")
        with self.db:
            # A stopped HTTP spike remains in the Prometheus lookback until the rule clears.
            self.db.executemany("DELETE FROM observed_signals WHERE target=? AND rule != 'error_rate_high'",
                                [(value,) for value in targets])
            self.db.executemany("DELETE FROM heal_attempts WHERE target=?", [(value,) for value in targets])
