from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import time
import traceback
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, Field

CURRENCY_RATES = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27}
REPORT_CACHE: dict[str, bytes] = {}

HTTP_REQUESTS = Counter("http_requests_total", "Total HTTP requests", ["method", "path", "status"])
HTTP_LATENCY = Histogram("http_request_duration_seconds", "HTTP request duration", ["method", "path"])
IN_FLIGHT = Gauge("http_in_flight_requests", "In-flight HTTP requests")
PAYMENTS_TOTAL = Counter("payments_total", "Payments processed", ["status"])


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname.lower(),
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        if record.exc_info:
            payload["trace"] = "".join(traceback.format_exception(*record.exc_info))
        return json.dumps(payload)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
logger = logging.getLogger("payments-api")
logger.setLevel(logging.INFO)
logger.handlers = [handler]
logger.propagate = False

DB_PATH = Path(os.getenv("PAYMENTS_DB_PATH", "/tmp/payments-api.db"))


def _get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@asynccontextmanager
async def lifespan(_app: FastAPI):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = _get_db()
    with conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS payments (
                id TEXT PRIMARY KEY,
                amount REAL NOT NULL,
                currency TEXT NOT NULL,
                usd_amount REAL NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inventory (
                sku TEXT PRIMARY KEY,
                stock INTEGER NOT NULL
            );
            INSERT OR IGNORE INTO inventory VALUES ('SKU-100', 500), ('SKU-200', 250);
        """)
    _app.state.db = conn
    logger.info("payments-api started")
    try:
        yield
    finally:
        conn.close()


app = FastAPI(title="Payments & Inventory API", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def instrument_requests(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid4().hex[:12]
    request.state.request_id = request_id
    path = request.url.path
    method = request.method
    start = time.monotonic()
    IN_FLIGHT.inc()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    except Exception:
        logger.exception("Unhandled error handling %s %s", method, path, extra={"request_id": request_id})
        PAYMENTS_TOTAL.labels(status="failed").inc()
        return Response(
            content=json.dumps({"detail": "Internal server error", "request_id": request_id}),
            status_code=500,
            media_type="application/json",
        )
    finally:
        elapsed = time.monotonic() - start
        IN_FLIGHT.dec()
        HTTP_REQUESTS.labels(method=method, path=path, status=str(status_code)).inc()
        HTTP_LATENCY.labels(method=method, path=path).observe(elapsed)


class PaymentCreate(BaseModel):
    amount: float = Field(gt=0)
    currency: str = "USD"


class RefundCreate(BaseModel):
    payment_id: str


class ReserveRequest(BaseModel):
    quantity: int = Field(gt=0)


class ExportRequest(BaseModel):
    size_mb: int = Field(default=16, ge=1, le=64)
    label: str = "ledger"


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    app.state.db.execute("SELECT 1").fetchone()
    return {"ready": True}


@app.get("/metrics")
def metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/payments", status_code=201)
def create_payment(body: PaymentCreate, request: Request):
    # Latent defect: unsupported currency raises unhandled KeyError -> 500 + stack trace.
    rate = CURRENCY_RATES[body.currency]
    pid = f"pay-{uuid4().hex[:10]}"
    usd_amount = round(body.amount * rate, 2)
    with app.state.db:
        app.state.db.execute(
            "INSERT INTO payments VALUES (?, ?, ?, ?, ?, ?)",
            (pid, body.amount, body.currency, usd_amount, "settled", datetime.now(UTC).isoformat()),
        )
    PAYMENTS_TOTAL.labels(status="settled").inc()
    logger.info("Payment settled %s (%s)", pid, body.currency, extra={"request_id": request.state.request_id})
    return {"id": pid, "amount": body.amount, "currency": body.currency, "usd_amount": usd_amount, "status": "settled"}


@app.get("/payments/{payment_id}")
def get_payment(payment_id: str):
    row = app.state.db.execute("SELECT * FROM payments WHERE id=?", (payment_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Payment not found")
    return dict(row)


@app.post("/refunds")
def create_refund(body: RefundCreate, request: Request):
    with app.state.db:
        cur = app.state.db.execute("UPDATE payments SET status='refunded' WHERE id=?", (body.payment_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Payment not found")
    PAYMENTS_TOTAL.labels(status="refunded").inc()
    logger.info("Payment refunded %s", body.payment_id, extra={"request_id": request.state.request_id})
    return {"payment_id": body.payment_id, "status": "refunded"}


@app.get("/inventory/{sku}")
def get_inventory(sku: str):
    row = app.state.db.execute("SELECT * FROM inventory WHERE sku=?", (sku,)).fetchone()
    if not row:
        raise HTTPException(404, "SKU not found")
    return dict(row)


@app.post("/inventory/{sku}/reserve")
def reserve_inventory(sku: str, body: ReserveRequest):
    with app.state.db:
        cur = app.state.db.execute(
            "UPDATE inventory SET stock = stock - ? WHERE sku=? AND stock >= ?",
            (body.quantity, sku, body.quantity),
        )
        if cur.rowcount == 0:
            raise HTTPException(409, "Insufficient stock or unknown SKU")
    row = app.state.db.execute("SELECT * FROM inventory WHERE sku=?", (sku,)).fetchone()
    return dict(row)


@app.post("/reports/export")
def export_report(body: ExportRequest, request: Request):
    # Latent memory leak: retains every exported buffer in REPORT_CACHE indefinitely.
    buf = b"R" * (body.size_mb * 1024 * 1024)
    key = f"{body.label}-{request.state.request_id}"
    REPORT_CACHE[key] = buf
    logger.info("Exported report %s (%d MiB cached=%d)", key, body.size_mb, len(REPORT_CACHE), extra={"request_id": request.state.request_id})
    return {"report_id": key, "bytes": len(buf), "cached_reports": len(REPORT_CACHE)}
