import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .schemas import AppView, TenantView

bearer = HTTPBearer(auto_error=False)


def generate_token() -> tuple[str, str, str]:
    token_id = secrets.token_hex(4)
    secret = secrets.token_urlsafe(24)
    plaintext = f"ah_{token_id}_{secret}"
    prefix = plaintext[:11]
    return plaintext, hash_token(plaintext), prefix


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def extract_prefix(token: str) -> str | None:
    if not token or not token.startswith("ah_") or len(token) < 16:
        return None
    parts = token.split("_", 2)
    if len(parts) != 3 or len(parts[1]) != 8 or not parts[2]:
        return None
    return token[:11]


def verify_token(plaintext: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_token(plaintext), expected_hash)


class RateLimiter:
    def __init__(self, max_events: int = 30, window_seconds: int = 60):
        self.max_events = max_events
        self.window_seconds = window_seconds
        self.events: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, bucket: deque[float], cutoff: float):
        while bucket and bucket[0] < cutoff:
            bucket.popleft()

    def check(self, key: str) -> bool:
        now_ts = time.monotonic()
        bucket = self.events[key]
        self._prune(bucket, now_ts - self.window_seconds)
        return len(bucket) < self.max_events

    def record(self, key: str) -> bool:
        now_ts = time.monotonic()
        bucket = self.events[key]
        self._prune(bucket, now_ts - self.window_seconds)
        if len(bucket) >= self.max_events:
            return False
        bucket.append(now_ts)
        return True


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _bearer_token(credentials: HTTPAuthorizationCredentials | None) -> str | None:
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None
    return credentials.credentials.strip()


async def require_tenant(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> TenantView:
    service = request.app.state.runtime
    ip = client_ip(request)
    if not service.auth_fail_limiter.check(ip):
        raise HTTPException(status_code=429, detail="Too many failed authentication attempts.")
    token = _bearer_token(credentials)
    prefix = extract_prefix(token or "")
    if token and prefix:
        record = service.store.find_tenant_by_prefix(prefix)
        if record and verify_token(token, record["admin_token_hash"]):
            return record["tenant"]
    service.auth_fail_limiter.record(ip)
    raise HTTPException(status_code=401, detail="Invalid or missing workspace admin token.")


async def require_ingest_app(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> AppView:
    service = request.app.state.runtime
    ip = client_ip(request)
    if not service.auth_fail_limiter.check(ip):
        raise HTTPException(status_code=429, detail="Too many failed authentication attempts.")
    token = _bearer_token(credentials)
    prefix = extract_prefix(token or "")
    if token and prefix:
        record = service.store.find_app_by_prefix(prefix)
        if record and verify_token(token, record["ingest_token_hash"]):
            return record["app"]
    service.auth_fail_limiter.record(ip)
    raise HTTPException(status_code=401, detail="Invalid or missing app ingest token.")
