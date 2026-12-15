from contextlib import asynccontextmanager, closing
import json
from pathlib import Path
import sqlite3
from threading import BoundedSemaphore
from time import monotonic

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data/catalog.sqlite"
EXPORT_LIMIT = 200_000
EXPORTS = BoundedSemaphore(2)
REQUESTS = Counter("http_requests", "HTTP responses", ("method", "route", "status"))
LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ("method", "route"))
RECORDS = Gauge("pharma_catalog_records", "Records in the imported Kaggle catalog")
EXPORT_ROWS = Counter("pharma_export_rows", "Rows serialized for catalog export")
EXPORT_ACTIVE = Gauge("pharma_exports_in_progress", "Catalog exports being assembled")
METADATA = {}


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
        if request.url.path not in {"/live", "/ready", "/metrics"}:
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
    try:
        with EXPORT_ACTIVE.track_inprogress(), closing(connect()) as db:
            where, params = filter_sql(q)
            rows = db.execute("SELECT * FROM medicines" + where + " ORDER BY id LIMIT ?", (*params, limit))
            items = [dict(row) for row in rows]
            result = JSONResponse({"dataset": METADATA, "items": items}, headers={
                "Content-Disposition": 'attachment; filename="pharma-catalog.json"',
            })
            EXPORT_ROWS.inc(len(items))
            return result
    finally:
        EXPORTS.release()
