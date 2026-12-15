from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from .schemas import (
    TERMINAL,
    Action,
    ActionStatus,
    AgentActionMessage,
    AppRegister,
    AppStatus,
    AppView,
    ConnectorStatus,
    EnvType,
    Incident,
    Metrics,
    MetricsTarget,
    Pods,
    Settings,
    Step,
    TenantView,
    now,
)

SCHEMA_VERSION = 2


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        self.db.execute("PRAGMA journal_mode = WAL")
        tables = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        version = 0
        if "schema_version" in tables:
            row = self.db.execute("SELECT MAX(version) FROM schema_version").fetchone()
            version = int(row[0] or 0) if row else 0
        if version != SCHEMA_VERSION:
            self.db.executescript("""
                DROP TABLE IF EXISTS actions;
                DROP TABLE IF EXISTS heal_attempts;
                DROP TABLE IF EXISTS observed_signals;
                DROP TABLE IF EXISTS incidents;
                DROP TABLE IF EXISTS apps;
                DROP TABLE IF EXISTS tenants;
                DROP TABLE IF EXISTS schema_version;
                CREATE TABLE schema_version (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                CREATE TABLE tenants (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    admin_token_hash TEXT NOT NULL,
                    admin_token_prefix TEXT NOT NULL,
                    settings_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX idx_tenants_prefix ON tenants(admin_token_prefix);
                CREATE TABLE apps (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    env_type TEXT NOT NULL,
                    target_json TEXT NOT NULL,
                    metrics_json TEXT,
                    k8s_namespace TEXT,
                    k8s_workload TEXT,
                    ingest_token_hash TEXT NOT NULL,
                    ingest_token_prefix TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_telemetry_at TEXT,
                    connector_json TEXT NOT NULL,
                    budget_reset_at TEXT,
                    UNIQUE(tenant_id, name)
                );
                CREATE UNIQUE INDEX idx_apps_k8s_unique ON apps(k8s_namespace, k8s_workload)
                    WHERE env_type = 'kubernetes';
                CREATE INDEX idx_apps_tenant ON apps(tenant_id);
                CREATE INDEX idx_apps_prefix ON apps(ingest_token_prefix);
                CREATE TABLE incidents (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    app_id TEXT NOT NULL,
                    env_type TEXT NOT NULL,
                    target TEXT NOT NULL,
                    app TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detected_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX idx_incident_time ON incidents(tenant_id, detected_at DESC);
                CREATE INDEX idx_incident_app ON incidents(tenant_id, app_id);
                CREATE INDEX idx_incident_status ON incidents(tenant_id, status);
                CREATE UNIQUE INDEX idx_incident_open ON incidents(tenant_id, app_id, rule)
                    WHERE status NOT IN ('resolved', 'escalated', 'failed');
                CREATE TABLE observed_signals (
                    tenant_id TEXT NOT NULL,
                    app_id TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    PRIMARY KEY(tenant_id, app_id, rule)
                );
                CREATE TABLE heal_attempts (
                    tenant_id TEXT NOT NULL,
                    app_id TEXT NOT NULL,
                    ts TEXT NOT NULL
                );
                CREATE INDEX idx_heal_budget ON heal_attempts(tenant_id, app_id, ts);
                CREATE TABLE actions (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    app_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE INDEX idx_actions_poll ON actions(app_id, status, created_at);
                CREATE INDEX idx_actions_incident ON actions(tenant_id, incident_id);
            """)
            with self.db:
                self.db.execute("INSERT INTO schema_version VALUES (?, ?)", (SCHEMA_VERSION, now().isoformat()))
        cols = {row[1] for row in self.db.execute("PRAGMA table_info(apps)")}
        if "budget_reset_at" not in cols:
            with self.db:
                self.db.execute("ALTER TABLE apps ADD COLUMN budget_reset_at TEXT")

    def close(self):
        self.db.close()

    # ---- Tenants ----

    @staticmethod
    def _tenant_from_row(row: sqlite3.Row) -> TenantView:
        return TenantView(
            id=row["id"],
            name=row["name"],
            settings=Settings.model_validate_json(row["settings_json"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def create_tenant(self, name: str, token_hash: str, token_prefix: str, settings: Settings) -> TenantView:
        tenant_id = f"ten-{uuid4().hex[:10]}"
        created = now()
        with self.db:
            self.db.execute(
                "INSERT INTO tenants VALUES (?, ?, ?, ?, ?, ?)",
                (tenant_id, name, token_hash, token_prefix, settings.model_dump_json(), created.isoformat()),
            )
        return TenantView(id=tenant_id, name=name, settings=settings, created_at=created)

    def get_tenant(self, tenant_id: str) -> TenantView | None:
        row = self.db.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        return self._tenant_from_row(row) if row else None

    def find_tenant_by_prefix(self, prefix: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM tenants WHERE admin_token_prefix=?", (prefix,)).fetchone()
        if not row:
            return None
        return {"tenant": self._tenant_from_row(row), "admin_token_hash": row["admin_token_hash"]}

    def update_tenant_settings(self, tenant_id: str, settings: Settings) -> TenantView | None:
        with self.db:
            self.db.execute("UPDATE tenants SET settings_json=? WHERE id=?", (settings.model_dump_json(), tenant_id))
        return self.get_tenant(tenant_id)

    def delete_tenant(self, tenant_id: str):
        with self.db:
            self.db.execute("DELETE FROM actions WHERE tenant_id=?", (tenant_id,))
            self.db.execute("DELETE FROM heal_attempts WHERE tenant_id=?", (tenant_id,))
            self.db.execute("DELETE FROM observed_signals WHERE tenant_id=?", (tenant_id,))
            self.db.execute("DELETE FROM incidents WHERE tenant_id=?", (tenant_id,))
            self.db.execute("DELETE FROM apps WHERE tenant_id=?", (tenant_id,))
            self.db.execute("DELETE FROM tenants WHERE id=?", (tenant_id,))

    # ---- Apps ----

    @staticmethod
    def _app_from_row(row: sqlite3.Row) -> AppView:
        conn_data = json.loads(row["connector_json"])
        connector = ConnectorStatus.model_validate(conn_data.get("connector", {}))
        pods = Pods.model_validate(conn_data.get("pods", {}))
        metrics = Metrics.model_validate(conn_data.get("metrics", {}))
        return AppView(
            id=row["id"],
            tenant_id=row["tenant_id"],
            name=row["name"],
            env_type=row["env_type"],
            target=json.loads(row["target_json"]),
            metrics_config=MetricsTarget.model_validate_json(row["metrics_json"]) if row["metrics_json"] else None,
            status=row["status"],
            connector=connector,
            pods=pods,
            metrics=metrics,
            last_incident_id=conn_data.get("last_incident_id"),
            created_at=datetime.fromisoformat(row["created_at"]),
            last_telemetry_at=datetime.fromisoformat(row["last_telemetry_at"]) if row["last_telemetry_at"] else None,
        )

    def create_app(self, tenant_id: str, req: AppRegister, token_hash: str, token_prefix: str) -> AppView:
        app_id = f"app-{uuid4().hex[:10]}"
        created = now()
        k8s_ns = req.target["namespace"] if req.env_type == "kubernetes" else None
        k8s_wl = req.target["workload"] if req.env_type == "kubernetes" else None
        initial_conn = {
            "connector": ConnectorStatus().model_dump(mode="json"),
            "pods": Pods().model_dump(mode="json"),
            "metrics": Metrics().model_dump(mode="json"),
            "last_incident_id": None,
        }
        with self.db:
            self.db.execute(
                """INSERT INTO apps (
                    id, tenant_id, name, env_type, target_json, metrics_json,
                    k8s_namespace, k8s_workload, ingest_token_hash, ingest_token_prefix,
                    status, created_at, last_telemetry_at, connector_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    app_id,
                    tenant_id,
                    req.name,
                    req.env_type,
                    json.dumps(req.target),
                    req.metrics.model_dump_json() if req.metrics else None,
                    k8s_ns,
                    k8s_wl,
                    token_hash,
                    token_prefix,
                    "pending_telemetry",
                    created.isoformat(),
                    None,
                    json.dumps(initial_conn),
                ),
            )
        app = self.get_app(tenant_id, app_id)
        assert app is not None
        return app

    def get_app(self, tenant_id: str, app_id: str) -> AppView | None:
        row = self.db.execute("SELECT * FROM apps WHERE id=? AND tenant_id=?", (app_id, tenant_id)).fetchone()
        return self._app_from_row(row) if row else None

    def get_app_internal(self, app_id: str) -> AppView | None:
        row = self.db.execute("SELECT * FROM apps WHERE id=?", (app_id,)).fetchone()
        return self._app_from_row(row) if row else None

    def list_apps(self, tenant_id: str) -> list[AppView]:
        rows = self.db.execute("SELECT * FROM apps WHERE tenant_id=? ORDER BY created_at DESC", (tenant_id,))
        return [self._app_from_row(row) for row in rows]

    def list_all_apps(self) -> list[AppView]:
        rows = self.db.execute("SELECT * FROM apps ORDER BY created_at ASC")
        return [self._app_from_row(row) for row in rows]

    def find_app_by_prefix(self, prefix: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM apps WHERE ingest_token_prefix=?", (prefix,)).fetchone()
        if not row:
            return None
        return {"app": self._app_from_row(row), "ingest_token_hash": row["ingest_token_hash"]}

    def rotate_app_token(self, tenant_id: str, app_id: str, token_hash: str, token_prefix: str) -> AppView | None:
        with self.db:
            cur = self.db.execute(
                "UPDATE apps SET ingest_token_hash=?, ingest_token_prefix=? WHERE id=? AND tenant_id=?",
                (token_hash, token_prefix, app_id, tenant_id),
            )
            if cur.rowcount == 0:
                return None
        return self.get_app(tenant_id, app_id)

    def save_app_state(
        self,
        app_id: str,
        status: AppStatus,
        connector: ConnectorStatus,
        pods: Pods,
        metrics: Metrics,
        last_incident_id: str | None,
        last_telemetry_at: datetime | None,
    ):
        payload = {
            "connector": connector.model_dump(mode="json"),
            "pods": pods.model_dump(mode="json"),
            "metrics": metrics.model_dump(mode="json"),
            "last_incident_id": last_incident_id,
        }
        with self.db:
            self.db.execute(
                "UPDATE apps SET status=?, last_telemetry_at=?, connector_json=? WHERE id=?",
                (
                    status,
                    last_telemetry_at.isoformat() if last_telemetry_at else None,
                    json.dumps(payload),
                    app_id,
                ),
            )

    def delete_app(self, tenant_id: str, app_id: str) -> bool:
        with self.db:
            cur = self.db.execute("DELETE FROM apps WHERE id=? AND tenant_id=?", (app_id, tenant_id))
            if cur.rowcount == 0:
                return False
            self.db.execute("DELETE FROM observed_signals WHERE tenant_id=? AND app_id=?", (tenant_id, app_id))
            self.db.execute("DELETE FROM heal_attempts WHERE tenant_id=? AND app_id=?", (tenant_id, app_id))
            self.db.execute("DELETE FROM actions WHERE tenant_id=? AND app_id=?", (tenant_id, app_id))
            self.db.execute("DELETE FROM incidents WHERE tenant_id=? AND app_id=?", (tenant_id, app_id))
            return True

    # ---- Incidents ----

    def get(self, incident_id: str, tenant_id: str | None = None) -> Incident | None:
        if tenant_id is None:
            row = self.db.execute("SELECT payload FROM incidents WHERE id=?", (incident_id,)).fetchone()
        else:
            row = self.db.execute(
                "SELECT payload FROM incidents WHERE id=? AND tenant_id=?",
                (incident_id, tenant_id),
            ).fetchone()
        return Incident.model_validate_json(row[0]) if row else None

    def list(self, tenant_id: str | None = None, status: str | None = None, app: str | None = None) -> list[Incident]:
        if tenant_id is None:
            rows = self.db.execute(
                """SELECT payload FROM incidents
                WHERE (? IS NULL OR status = ?) AND (? IS NULL OR app = ? OR app_id = ? OR target = ?)
                ORDER BY detected_at DESC""",
                (status, status, app, app, app, app),
            )
        else:
            rows = self.db.execute(
                """SELECT payload FROM incidents
                WHERE tenant_id = ? AND (? IS NULL OR status = ?) AND (? IS NULL OR app = ? OR app_id = ? OR target = ?)
                ORDER BY detected_at DESC""",
                (tenant_id, status, status, app, app, app, app),
            )
        return [Incident.model_validate_json(row[0]) for row in rows]

    def seen(self, tenant_id: str | None = None, app_id: str | None = None) -> set[tuple[str, str]]:
        if tenant_id is None:
            rows = self.db.execute("SELECT app_id, rule FROM observed_signals")
            return {(r[0], r[1]) for r in rows}
        if app_id is None:
            rows = self.db.execute("SELECT app_id, rule FROM observed_signals WHERE tenant_id=?", (tenant_id,))
            return {(r[0], r[1]) for r in rows}
        rows = self.db.execute(
            "SELECT app_id, rule FROM observed_signals WHERE tenant_id=? AND app_id=?",
            (tenant_id, app_id),
        )
        return {(r[0], r[1]) for r in rows}

    def release_cleared(
        self,
        tenant_id: str,
        observed: set[tuple[str, str]],
        rules: set[str],
        app_id: str | None = None,
    ):
        cleared = [
            (tenant_id, aid, rule)
            for aid, rule in self.seen(tenant_id, app_id=app_id) - observed
            if rule in rules
        ]
        if cleared:
            with self.db:
                self.db.executemany(
                    "DELETE FROM observed_signals WHERE tenant_id=? AND app_id=? AND rule=?",
                    cleared,
                )

    @staticmethod
    def _key(incident: Incident) -> tuple[str, str, str]:
        return incident.tenant_id, incident.target_key, incident.signal.rule_id

    def create(self, incident: Incident) -> bool:
        app_key = incident.target_key
        if not incident.app_id:
            incident.app_id = app_key
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO observed_signals VALUES (?, ?, ?)",
                    (incident.tenant_id, app_key, incident.signal.rule_id),
                )
                self.db.execute(
                    "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        incident.id,
                        incident.tenant_id,
                        app_key,
                        incident.env_type,
                        incident.workload_id or app_key,
                        incident.app,
                        incident.signal.rule_id,
                        incident.status,
                        incident.detected_at.isoformat(),
                        incident.model_dump_json(),
                    ),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def save(self, incident: Incident):
        with self.db:
            self.db.execute(
                "UPDATE incidents SET status=?, payload=? WHERE id=? AND tenant_id=?",
                (incident.status, incident.model_dump_json(), incident.id, incident.tenant_id),
            )

    def advance(self, incident: Incident, step: Step):
        incident.healing_steps.append(step)
        self.save(incident)

    def recent_attempts(self, tenant_id_or_target: str, app_id: str | None = None) -> list[float]:
        since = (now() - timedelta(hours=1)).isoformat()
        if app_id is None:
            result = self.db.execute(
                "SELECT ts FROM heal_attempts WHERE app_id=? AND ts>=? ORDER BY ts DESC",
                (tenant_id_or_target, since),
            )
        else:
            result = self.db.execute(
                "SELECT ts FROM heal_attempts WHERE tenant_id=? AND app_id=? AND ts>=? ORDER BY ts DESC",
                (tenant_id_or_target, app_id, since),
            )
        return [datetime.fromisoformat(ts).timestamp() for ts, in result]

    def reserve(self, incident: Incident):
        incident.action_attempts += 1
        app_key = incident.target_key
        with self.db:
            self.db.execute(
                "INSERT INTO heal_attempts VALUES (?, ?, ?)",
                (incident.tenant_id, app_key, now().isoformat()),
            )
            self.db.execute(
                "UPDATE incidents SET status=?, payload=? WHERE id=? AND tenant_id=?",
                (incident.status, incident.model_dump_json(), incident.id, incident.tenant_id),
            )

    def recurrence_count(self, tenant_id: str, app_id: str, rule_id: str, within_seconds: int = 3600) -> int:
        since = (now() - timedelta(seconds=within_seconds)).isoformat()
        app_row = self.db.execute(
            "SELECT budget_reset_at FROM apps WHERE id=? AND tenant_id=?",
            (app_id, tenant_id),
        ).fetchone()
        if app_row and app_row["budget_reset_at"]:
            since = max(since, app_row["budget_reset_at"])
        row = self.db.execute(
            """SELECT COUNT(*) FROM incidents
            WHERE tenant_id=? AND app_id=? AND rule=? AND status='resolved' AND detected_at>=?""",
            (tenant_id, app_id, rule_id, since),
        ).fetchone()
        return int(row[0]) if row else 0

    def reset_app_budget(self, tenant_id: str, app_id: str) -> bool:
        with self.db:
            cur = self.db.execute(
                "UPDATE apps SET budget_reset_at=? WHERE id=? AND tenant_id=?",
                (now().isoformat(), app_id, tenant_id),
            )
            if cur.rowcount == 0:
                return False
            self.db.execute("DELETE FROM heal_attempts WHERE tenant_id=? AND app_id=?", (tenant_id, app_id))
            self.db.execute("DELETE FROM observed_signals WHERE tenant_id=? AND app_id=?", (tenant_id, app_id))
            return True

    def reconcile_startup(self):
        for item in self.list():
            if item.status not in TERMINAL | {"detected", "awaiting_approval"}:
                self.finish(
                    item,
                    "escalated",
                    "interrupted",
                    "Backend restarted during processing. Inspect the workload before retrying.",
                )

    def finish(self, item: Incident, status, resolution: str, reason: str):
        item.status = status
        item.resolution = resolution
        item.outcome_reason = reason
        item.resolved_at = now()
        if item.verified:
            item.time_to_heal_seconds = round((item.resolved_at - item.detected_at).total_seconds(), 2)
        self.advance(
            item,
            Step(
                step="Incident resolved" if status == "resolved" else "Incident escalated",
                stage="resolved" if status == "resolved" else None,
                status="done" if status == "resolved" else "failed",
                detail=reason,
            ),
        )

    # ---- Agent Actions ----

    def create_action(
        self,
        tenant_id: str,
        app_id: str,
        incident_id: str,
        action_type: Action,
        params: dict[str, Any],
        ttl_seconds: int = 60,
    ) -> str:
        action_id = f"act-{uuid4().hex[:10]}"
        created = now()
        expires = created + timedelta(seconds=ttl_seconds)
        with self.db:
            self.db.execute(
                "INSERT INTO actions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    action_id,
                    tenant_id,
                    app_id,
                    incident_id,
                    action_type,
                    json.dumps(params),
                    "pending",
                    None,
                    created.isoformat(),
                    expires.isoformat(),
                ),
            )
        return action_id

    def get_action(self, action_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "tenant_id": row["tenant_id"],
            "app_id": row["app_id"],
            "incident_id": row["incident_id"],
            "action_type": row["action_type"],
            "params": json.loads(row["params_json"]),
            "status": row["status"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
        }

    def expire_stale_actions(self):
        cutoff = now().isoformat()
        with self.db:
            self.db.execute(
                "UPDATE actions SET status='expired' WHERE status IN ('pending', 'delivered') AND expires_at < ?",
                (cutoff,),
            )

    def poll_pending_actions(self, app: AppView) -> list[AgentActionMessage]:
        self.expire_stale_actions()
        rows = self.db.execute(
            "SELECT * FROM actions WHERE app_id=? AND tenant_id=? AND status='pending' ORDER BY created_at ASC",
            (app.id, app.tenant_id),
        ).fetchall()
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        with self.db:
            self.db.executemany("UPDATE actions SET status='delivered' WHERE id=?", [(aid,) for aid in ids])
        env_type: EnvType = app.env_type
        assert env_type in {"docker", "vm"}
        return [
            AgentActionMessage(
                id=row["id"],
                incident_id=row["incident_id"],
                action_type=row["action_type"],
                env_type=env_type,
                target=app.target,
                params=json.loads(row["params_json"]),
                expires_at=datetime.fromisoformat(row["expires_at"]),
            )
            for row in rows
        ]

    def complete_action(
        self,
        app: AppView,
        action_id: str,
        status: ActionStatus,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        row = self.db.execute(
            "SELECT * FROM actions WHERE id=? AND app_id=? AND tenant_id=?",
            (action_id, app.id, app.tenant_id),
        ).fetchone()
        if not row:
            return None
        if row["status"] in {"ok", "failed", "rejected", "expired"}:
            return None
        with self.db:
            self.db.execute(
                "UPDATE actions SET status=?, result_json=? WHERE id=?",
                (status, json.dumps(result), action_id),
            )
        return self.get_action(action_id)
