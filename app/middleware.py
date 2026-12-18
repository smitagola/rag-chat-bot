import logging
import time
from collections import defaultdict, deque
from threading import Lock
from typing import Callable

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("fooddesk.http")


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Lightweight sliding-window per-IP rate limiter for API routes."""

    def __init__(self, app, max_per_minute: int = 60, ingest_max_per_minute: int = 15):
        super().__init__(app)
        self.max_per_minute = max_per_minute
        self.ingest_max_per_minute = ingest_max_per_minute
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._ingest_hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def _check(self, bucket: dict[str, deque[float]], key: str, limit: int, now: float) -> bool:
        cutoff = now - 60.0
        with self._lock:
            q = bucket[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        path = request.url.path
        if request.method == "OPTIONS" or not path.startswith("/api/"):
            return await call_next(request)

        ip = request.client.host if request.client else "unknown"
        now = time.time()

        if path.startswith("/api/v1/ingest"):
            if not self._check(self._ingest_hits, ip, self.ingest_max_per_minute, now):
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Ingest rate limit exceeded — please wait a minute."},
                )

        if not self._check(self._hits, ip, self.max_per_minute, now):
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests — please slow down."},
            )

        start = time.perf_counter()
        response = await call_next(request)
        ms = int((time.perf_counter() - start) * 1000)
        logger.info("%s %s -> %s (%dms)", request.method, path, response.status_code, ms)
        return response
