"""HTTP-level performance middleware (pure ASGI, no response buffering for media).

* ``ResponseCacheMiddleware``
    - Public JSON GET endpoints (the content lists the website reads) are kept
      in an in-process cache, so repeat requests skip SQLite and Pydantic.
    - Every JSON GET gets a weak ETag; a matching ``If-None-Match`` returns
      ``304`` with no body.
    - Any successful write (POST/PUT/PATCH/DELETE) bumps a shared version token
      stored in a small file, which every worker process checks, so all
      processes drop their cache immediately and nobody sees stale content.
* ``SelectiveGZipMiddleware`` compresses JSON/text but leaves images, PDFs and
  video alone (they are already compressed; gzipping them only burns CPU).
* ``SecurityHeadersMiddleware`` is the old ``BaseHTTPMiddleware`` rewritten as
  plain ASGI, which avoids its per-request overhead and lets media stream.
"""

import hashlib
import os
import threading
import time
import uuid
from collections import OrderedDict

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

from database import BASE_DIR

VERSION_FILE = os.getenv("CACHE_VERSION_FILE", os.path.join(BASE_DIR, ".cache_version"))

# GET endpoints whose JSON is the same for every visitor.
PUBLIC_PREFIXES = (
    "/api/achievements", "/api/circulars", "/api/teams", "/api/cargos",
    "/api/services", "/api/licenses", "/api/branches", "/api/exchange-rates",
    "/api/fleets", "/api/owner-image", "/api/hero-video",
)
MEDIA_SUFFIXES = ("/image", "/content", "/pdf")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Writes that never change cached public content (logins, contact form).
NO_INVALIDATE_PREFIXES = ("/api/auth", "/api/contact")

CACHE_TTL_SECONDS = 300      # safety net; writes invalidate immediately anyway
CACHE_MAX_ENTRIES = 256


class _VersionToken:
    """A token shared by all worker processes through a tiny file."""

    def __init__(self, path):
        self.path = path
        self.local = uuid.uuid4().hex  # used if the file cannot be written
        self.file_ok = True

    def read(self) -> str:
        if self.file_ok:
            try:
                with open(self.path, "r") as f:
                    return f.read().strip() or self.local
            except FileNotFoundError:
                self.bump()
                return self.read() if self.file_ok else self.local
            except OSError:
                self.file_ok = False
        return self.local

    def bump(self):
        token = uuid.uuid4().hex
        self.local = token
        try:
            tmp = f"{self.path}.{os.getpid()}.tmp"
            with open(tmp, "w") as f:
                f.write(token)
            os.replace(tmp, self.path)
        except OSError:
            # Without a shared file we cannot invalidate other processes, so
            # stop caching JSON server-side rather than risk stale data.
            self.file_ok = False


def _is_public(path: str) -> bool:
    return path.startswith(PUBLIC_PREFIXES) and not path.endswith(MEDIA_SUFFIXES)


def _etag_matches(if_none_match: str, etag: str) -> bool:
    if not if_none_match:
        return False
    bare = etag.removeprefix("W/")
    return any(t.strip() == "*" or t.strip().removeprefix("W/") == bare for t in if_none_match.split(","))


class ResponseCacheMiddleware:
    def __init__(self, app):
        self.app = app
        self.version = _VersionToken(VERSION_FILE)
        self.cache = OrderedDict()  # key -> (version, stored_at, status, headers, body, etag)
        self.lock = threading.Lock()
        self.server_cache_enabled = True

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        method = scope["method"]
        if method in WRITE_METHODS:
            if scope["path"].startswith(NO_INVALIDATE_PREFIXES):
                return await self.app(scope, receive, send)
            return await self._handle_write(scope, receive, send)
        if method not in ("GET", "HEAD"):
            return await self.app(scope, receive, send)

        path = scope["path"]
        req_headers = Headers(scope=scope)
        public = _is_public(path)
        key = (path, scope.get("query_string", b""))
        version = self.version.read() if public and self.version.file_ok else None

        if version is not None:
            with self.lock:
                hit = self.cache.get(key)
                if hit and hit[0] == version and time.monotonic() - hit[1] < CACHE_TTL_SECONDS:
                    self.cache.move_to_end(key)
                else:
                    hit = None
            if hit:
                _, _, status, headers, body, etag = hit
                return await self._send(send, req_headers, status, headers, body, etag, method, cache_state="HIT")

        # Run the endpoint; buffer only JSON responses (media streams through).
        start_msg = None
        chunks = []
        passthrough = False

        async def capture(message):
            nonlocal start_msg, passthrough
            if message["type"] == "http.response.start":
                ctype = Headers(raw=message["headers"]).get("content-type", "")
                if not ctype.startswith("application/json"):
                    passthrough = True
                    await send(message)
                    return
                start_msg = message
                return
            if passthrough:
                await send(message)
                return
            if message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    body = b"".join(chunks)
                    status = start_msg["status"]
                    headers = [(k, v) for k, v in start_msg["headers"] if k.lower() not in (b"content-length", b"etag", b"cache-control")]
                    etag = 'W/"%s"' % hashlib.sha1(body).hexdigest()[:20]
                    if version is not None and status == 200:
                        with self.lock:
                            self.cache[key] = (version, time.monotonic(), status, headers, body, etag)
                            self.cache.move_to_end(key)
                            while len(self.cache) > CACHE_MAX_ENTRIES:
                                self.cache.popitem(last=False)
                    await self._send(send, req_headers, status, headers, body, etag if status == 200 else None,
                                     method, cache_state="MISS" if version is not None else None, public=public)
            else:
                await send(message)

        await self.app(scope, receive, capture)

    async def _send(self, send, req_headers, status, headers, body, etag, method, cache_state=None, public=True):
        out = MutableHeaders(raw=list(headers))
        if public and "authorization" not in req_headers:
            out["Cache-Control"] = "public, no-cache"   # always revalidate; 304s are nearly free
        else:
            out["Cache-Control"] = "private, no-cache"
        if cache_state:
            out["X-Cache"] = cache_state
        if etag:
            out["ETag"] = etag
            if _etag_matches(req_headers.get("if-none-match", ""), etag):
                del out["content-type"]
                await send({"type": "http.response.start", "status": 304, "headers": out.raw})
                await send({"type": "http.response.body", "body": b""})
                return
        out["Content-Length"] = str(len(body))
        await send({"type": "http.response.start", "status": status, "headers": out.raw})
        await send({"type": "http.response.body", "body": b"" if method == "HEAD" else body})

    async def _handle_write(self, scope, receive, send):
        bumped = False

        async def wrapped(message):
            nonlocal bumped
            # Invalidate before the client sees the response, so its very next
            # GET (on any worker) is guaranteed to be fresh.
            if message["type"] == "http.response.start" and message["status"] < 400 and not bumped:
                bumped = True
                self.version.bump()
                with self.lock:
                    self.cache.clear()
            await send(message)

        await self.app(scope, receive, wrapped)


class SelectiveGZipMiddleware:
    def __init__(self, app, minimum_size=500):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].endswith(MEDIA_SUFFIXES):
            return await self.app(scope, receive, send)
        return await self.gzip(scope, receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app, hsts=False):
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def wrapped(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                h["X-Content-Type-Options"] = "nosniff"
                h["Referrer-Policy"] = "strict-origin-when-cross-origin"
                h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                if self.hsts:
                    h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            await send(message)

        await self.app(scope, receive, wrapped)
