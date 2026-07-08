"""
Ping service demonstrating three composed middleware layers:

  1. Request-context propagation (X-Request-ID)
  2. Scoped CORS (explicit origin allowlist, no wildcard)
  3. Per-client rate limiting (X-Client-Id)

Middleware add order matters. Starlette wraps middleware in the REVERSE
order they're added -- the last one added becomes the OUTERMOST layer,
running first on the way in and last on the way out. We need:

    RequestContextMiddleware   (outermost -- must see/annotate every
                                 response, even ones short-circuited by
                                 layers inside it, e.g. a 429)
    CORSMiddleware             (middle -- must wrap RateLimitMiddleware so
                                 its short-circuited 429 responses still
                                 get proper CORS headers; this is the same
                                 bug class we hit and fixed on the orders
                                 API earlier this session)
    RateLimitMiddleware        (innermost)
    route handlers

So we call app.add_middleware() in the OPPOSITE order: RateLimitMiddleware
first, then CORSMiddleware, then RequestContextMiddleware last.
"""

import time
import uuid
from collections import defaultdict, deque
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

ASSIGNED_ORIGIN = "https://app-iubz3z.example.com"
EXAM_PAGE_ORIGIN = "https://exam.sanand.workers.dev"
ALLOWED_ORIGINS = [ASSIGNED_ORIGIN, EXAM_PAGE_ORIGIN]

RATE_LIMIT = 13            # requests
RATE_WINDOW_SECONDS = 10   # per this many seconds

LOGGED_IN_EMAIL = "26ds1000040@ds.study.iitm.ac.in"

app = FastAPI(title="Ping Service")

_client_buckets: dict[str, deque] = defaultdict(deque)


# --------------------------------------------------------------------------
# Middleware 3: per-client rate limiting (innermost)
# --------------------------------------------------------------------------

class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)

        client_id = request.headers.get("x-client-id")

        if client_id:
            now = time.monotonic()
            bucket = _client_buckets[client_id]
            while bucket and now - bucket[0] > RATE_WINDOW_SECONDS:
                bucket.popleft()

            if len(bucket) >= RATE_LIMIT:
                retry_after = max(1, int(RATE_WINDOW_SECONDS - (now - bucket[0])) + 1)
                return JSONResponse(
                    status_code=429,
                    content={"detail": "rate limit exceeded", "limit": RATE_LIMIT},
                    headers={"Retry-After": str(retry_after)},
                )

            bucket.append(now)

        return await call_next(request)


# --------------------------------------------------------------------------
# Middleware 1: request-context propagation (outermost)
# --------------------------------------------------------------------------

class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response


# --------------------------------------------------------------------------
# Wire up middleware in the order described in the module docstring.
# --------------------------------------------------------------------------

app.add_middleware(RateLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,   # explicit list -- never "*"
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],  # so browser JS can read it (not in
                                       # the default safelist otherwise)
)

app.add_middleware(RequestContextMiddleware)


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@app.options("/{rest_of_path:path}")
async def cors_preflight_fallback(rest_of_path: str):
    """Belt-and-suspenders catch-all so OPTIONS never falls through to a
    bare 405 for a route that doesn't explicitly declare it -- CORSMiddleware
    already answers real preflight requests before this would ever run."""
    return Response(status_code=200)


@app.get("/ping")
async def ping(request: Request):
    return {"email": LOGGED_IN_EMAIL, "request_id": request.state.request_id}


@app.get("/")
async def root():
    return {"status": "ok", "service": "ping-service"}
