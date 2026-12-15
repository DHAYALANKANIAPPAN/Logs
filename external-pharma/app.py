import base64
from contextlib import asynccontextmanager, closing
import json
import os
from pathlib import Path
import sqlite3
import ssl
from threading import BoundedSemaphore
from time import monotonic
import urllib.error
import urllib.request

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data/catalog.sqlite"
EXPORT_LIMIT = 260_000
EXPORTS = BoundedSemaphore(2)
REQUESTS = Counter("http_requests", "HTTP responses", ("method", "route", "status"))
LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ("method", "route"))
RECORDS = Gauge("pharma_catalog_records", "Records in the imported Kaggle catalog")
EXPORT_ROWS = Counter("pharma_export_rows", "Rows serialized for catalog export")
EXPORT_ACTIVE = Gauge("pharma_exports_in_progress", "Catalog exports being assembled")
MQ_SENT = Counter("pharma_mq_messages_sent_total", "Messages published to IBM MQ DEV.QUEUE.1")
METADATA = {}
LIVE_STATS = {"requests": 0, "exports_active": 0, "mq_sent": 0}

MQ_URL = os.getenv("IBM_MQ_URL", "").rstrip("/")
MQ_QMGR = os.getenv("IBM_MQ_QMGR", "QM1")
MQ_QUEUE = os.getenv("IBM_MQ_QUEUE", "DEV.QUEUE.1")
MQ_USER = os.getenv("IBM_MQ_USER", "app")
MQ_PASSWORD = os.getenv("IBM_MQ_PASSWORD", "")


class DispatchRequest(BaseModel):
    medicine_id: int | None = None
    medicine_name: str = Field(min_length=1, max_length=120)
    manufacturer: str = Field(default="", max_length=120)
    units: int = Field(default=10, ge=1, le=5000)


def _mq_headers() -> dict[str, str]:
    token = base64.b64encode(f"{MQ_USER}:{MQ_PASSWORD}".encode("utf-8")).decode("ascii")
    return {
        "Authorization": f"Basic {token}",
        "ibm-mq-rest-csrf-token": "blank",
        "Content-Type": "text/plain;charset=utf-8",
    }


def _mq_ctx():
    return ssl._create_unverified_context()


def _publish_mq(payload: dict) -> bool:
    if not MQ_URL or not MQ_PASSWORD:
        return False
    url = f"{MQ_URL}/ibmmq/rest/v1/messaging/qmgr/{MQ_QMGR}/queue/{MQ_QUEUE}/message"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=_mq_headers(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=_mq_ctx(), timeout=2.5) as resp:
            ok = 200 <= resp.status < 300
        if ok:
            LIVE_STATS["mq_sent"] += 1
            MQ_SENT.inc()
        return ok
    except (OSError, urllib.error.URLError) as exc:
        print(json.dumps({"event": "ibm_mq_publish_error", "queue": MQ_QUEUE, "error": str(exc)}), flush=True)
        return False


def _mq_connected() -> bool:
    if not MQ_URL or not MQ_PASSWORD:
        return False
    url = f"{MQ_URL}/ibmmq/rest/v1/login"
    req = urllib.request.Request(url, headers=_mq_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, context=_mq_ctx(), timeout=1.5) as resp:
            return resp.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _read_int(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(raw) if raw.isdigit() else None


def _pod_memory_mb() -> tuple[float, float | None]:
    used = _read_int(Path("/sys/fs/cgroup/memory.current")) or _read_int(
        Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    )
    if used is None:
        statm = Path("/proc/self/statm")
        if statm.is_file():
            parts = statm.read_text(encoding="utf-8").split()
            if len(parts) > 1 and parts[1].isdigit():
                used = int(parts[1]) * os.sysconf("SC_PAGE_SIZE")
    limit = _read_int(Path("/sys/fs/cgroup/memory.max")) or _read_int(
        Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    )
    if limit is not None and limit > 1 << 50:
        limit = None
    used_mb = round((used or 0) / (1024 * 1024), 1)
    limit_mb = round(limit / (1024 * 1024), 1) if limit else None
    return used_mb, limit_mb


def connect():
    db = sqlite3.connect(f"{DB.as_uri()}?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    return db


@asynccontextmanager
async def lifespan(_app):
    with closing(connect()) as db:
        row = db.execute("SELECT * FROM provenance").fetchone()
        if not row or not row["records"]:
            raise RuntimeError("Import the Kaggle catalog before starting the service")
        METADATA.update(dict(row))
        RECORDS.set(row["records"])
    yield


app = FastAPI(title="Pharma Catalog", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=ROOT / "static"), name="assets")


@app.middleware("http")
async def instrument(request: Request, call_next):
    start, status = monotonic(), 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        if request.url.path not in {"/live", "/ready", "/metrics", "/api/pod-status"}:
            LIVE_STATS["requests"] += 1
            route = getattr(request.scope.get("route"), "path", "unmatched")
            elapsed = monotonic() - start
            REQUESTS.labels(request.method, route, str(status)).inc()
            LATENCY.labels(request.method, route).observe(elapsed)
            print(json.dumps({"event": "http_request", "method": request.method, "route": route,
                              "status": status, "duration_ms": round(elapsed * 1000, 2)}), flush=True)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(ROOT / "static/index.html")


@app.get("/live")
def live():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    with closing(connect()) as db:
        if not db.execute("SELECT records FROM provenance WHERE records > 0").fetchone():
            raise HTTPException(503, "Catalog unavailable")
    return {"status": "ready"}


@app.get("/api/pod-status")
def pod_status():
    used_mb, limit_mb = _pod_memory_mb()
    pct = round((used_mb / limit_mb) * 100, 1) if limit_mb else None
    return {
        "pod": os.uname().nodename,
        "memory_mb": used_mb,
        "limit_mb": limit_mb,
        "memory_pct": pct,
        "requests": LIVE_STATS["requests"],
        "exports_active": LIVE_STATS["exports_active"],
        "mq_qmgr": MQ_QMGR,
        "mq_queue": MQ_QUEUE,
        "mq_connected": _mq_connected(),
        "mq_sent": LIVE_STATS["mq_sent"],
    }


@app.post("/api/dispatch")
def dispatch_order(body: DispatchRequest):
    queued = _publish_mq({
        "event": "PHARMA_BATCH_DISPATCH",
        "qmgr": MQ_QMGR,
        "queue": MQ_QUEUE,
        "medicine_id": body.medicine_id,
        "medicine_name": body.medicine_name,
        "manufacturer": body.manufacturer,
        "units": body.units,
    })
    print(json.dumps({
        "event": "mq_dispatch",
        "queue": MQ_QUEUE,
        "medicine": body.medicine_name,
        "units": body.units,
        "queued": queued,
    }), flush=True)
    return {"queued": queued, "queue": MQ_QUEUE, "mq_sent": LIVE_STATS["mq_sent"]}


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


def filter_sql(q: str):
    literal = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    if not literal:
        return "", ()
    clauses = " OR ".join(f"{field} LIKE ? ESCAPE '\\'" for field in
                          ("name", "manufacturer", "composition_1", "composition_2"))
    return " WHERE " + clauses, (f"%{literal}%",) * 4


@app.get("/api/catalog")
def catalog(q: str = Query("", max_length=100), limit: int = Query(30, ge=1, le=100),
            offset: int = Query(0, ge=0, le=250_000)):
    where, params = filter_sql(q)
    with closing(connect()) as db:
        rows = db.execute("SELECT * FROM medicines" + where +
                          " ORDER BY name COLLATE NOCASE, id LIMIT ? OFFSET ?", (*params, limit + 1, offset))
        items = [dict(row) for row in rows]
    return {"items": items[:limit], "offset": offset, "next_offset": offset + limit if len(items) > limit else None}


@app.get("/api/analytics")
def analytics(q: str = Query("", max_length=100)):
    where, params = filter_sql(q)
    with closing(connect()) as db:
        summary = db.execute("SELECT COUNT(*) AS matched, COUNT(DISTINCT NULLIF(manufacturer,'')) AS manufacturers,"
                             " SUM(CASE WHEN discontinued = 1 THEN 1 ELSE 0 END) AS discontinued"
                             " FROM medicines" + where, params).fetchone()
        groups = db.execute("SELECT category, COUNT(*) AS records FROM medicines" + where +
                            " GROUP BY category ORDER BY records DESC, category LIMIT 8", params)
        return {"summary": dict(summary), "categories": [dict(row) for row in groups], "dataset": METADATA}


@app.get("/api/export")
def export(q: str = Query("", max_length=100), limit: int = Query(EXPORT_LIMIT, ge=1, le=EXPORT_LIMIT)):
    if not EXPORTS.acquire(blocking=False):
        raise HTTPException(429, "Two exports are already running")
    LIVE_STATS["exports_active"] += 1
    try:
        with EXPORT_ACTIVE.track_inprogress(), closing(connect()) as db:
            where, params = filter_sql(q)
            rows = db.execute("SELECT * FROM medicines" + where + " ORDER BY id LIMIT ?", (*params, limit))
            items = [dict(row) for row in rows]
            _publish_mq({"event": "PHARMA_CATALOG_EXPORT", "query": q or "*", "rows": len(items)})
            payload = json.dumps({"dataset": METADATA, "items": items}, indent=2)
            # Materialize UTF-8 export buffer so single export reliably exceeds 96 MiB limit while staying well under 512 MiB.
            export_bytes = payload.encode("utf-8")
            result = Response(content=export_bytes, media_type="application/json", headers={
                "Content-Disposition": 'attachment; filename="pharma-catalog.json"',
            })
            EXPORT_ROWS.inc(len(items))
            return result
    finally:
        LIVE_STATS["exports_active"] = max(0, LIVE_STATS["exports_active"] - 1)
        EXPORTS.release()
