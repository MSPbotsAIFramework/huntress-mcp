# Copyright 2026 MSPbots.ai
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Async client for the Huntress REST API (v1)."""

import asyncio
import base64
import logging
import time
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx

from ._json import error_envelope
from .config import API_BASE_URL

logger = logging.getLogger("huntress_mcp.api")

_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
_MAX_RETRIES = 2
_MAX_BACKOFF_SECONDS = 20.0
# Whole-call budget including retries; the gateway times a tool call out at 120s.
_CALL_BUDGET_SECONDS = 100.0

# One connection pool for the process. It never holds credentials: the
# Authorization header is built per request from the caller's own key, so
# sharing the pool across tenants is safe.
_shared_http_client: httpx.AsyncClient | None = None


class _RejectAllCookies(DefaultCookiePolicy):
    """Never store or send a cookie: the HTTP client is shared by every tenant."""

    def set_ok(self, cookie, request) -> bool:  # noqa: ANN001 - stdlib signature
        return False

    def return_ok(self, cookie, request) -> bool:  # noqa: ANN001 - stdlib signature
        return False


def _no_cookies() -> CookieJar:
    # A plain CookieJar: httpx uses it as is (an httpx.Cookies would be copied into a default jar).
    return CookieJar(policy=_RejectAllCookies())


def _get_shared_http_client() -> httpx.AsyncClient:
    global _shared_http_client
    if _shared_http_client is None:
        _shared_http_client = httpx.AsyncClient(cookies=_no_cookies(), timeout=_TIMEOUT)
    return _shared_http_client


# status_code -> (error code, retryable). 0 means no HTTP response at all
# (connection error or timeout).
_STATUS_TO_CODE: dict[int, tuple[str, bool]] = {
    0: ("upstream_error", True),
    400: ("invalid_argument", False),
    401: ("unauthorized", False),
    403: ("unauthorized", False),
    404: ("not_found", False),
    409: ("invalid_argument", False),
    422: ("invalid_argument", False),
    429: ("rate_limited", True),
}


def classify_status(status_code: int) -> tuple[str, bool]:
    if status_code in _STATUS_TO_CODE:
        return _STATUS_TO_CODE[status_code]
    if status_code >= 500:
        return "upstream_error", True
    if status_code >= 400:
        return "invalid_argument", False
    return "upstream_error", True


# A write that failed this way never reached the vendor; any other failure without an answer may have.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class HuntressError(Exception):
    """``write`` marks a failed change: it is never reported as retryable."""

    def __init__(self, status_code: int, message: str, *, write: bool = False):
        self.status_code = status_code
        self.message = message
        self.write = write
        super().__init__(f"Huntress API error {status_code}: {message}")

    def to_envelope(self) -> str:
        code, retryable = classify_status(self.status_code)
        # a 429 means the change was not carried out, so it can be sent again; any other failed change is never retryable
        return error_envelope(code, self.message, retryable and (not self.write or self.status_code == 429))


def _write_error(status_code: int, *, sent: bool = True, detail: str = "") -> HuntressError:
    """The error for a change that got no clear answer. It is sent once and never again (T-862)."""
    if not sent:
        return HuntressError(0, "Could not connect to Huntress. The request was not sent.", write=True)
    what = f"Huntress answered HTTP {status_code}" if status_code else "Huntress did not answer"
    if detail:
        what += f" ({detail[:300]})"
    return HuntressError(
        status_code,
        f"Result unknown: {what}. The change may already have been carried out. "
        "Check in Huntress first; do not run it again before that.",
        write=True,
    )


def _rate_limited(detail: str = "") -> HuntressError:
    """HTTP 429: Huntress refused the change before doing anything, so sending it again later is safe."""
    msg = "Huntress is rate limiting this key (HTTP 429). The change was NOT carried out. Wait a little, then send it again."
    if detail:
        msg += f" ({detail[:300]})"
    return HuntressError(429, msg, write=True)


@dataclass(frozen=True)
class HuntressCredentials:
    api_key: str
    api_secret: str

    def __repr__(self) -> str:  # never leak the key pair into logs or tracebacks
        return "HuntressCredentials(keys=<redacted>)"


class HuntressClient:
    """Thin wrapper over the Huntress API for one caller's key pair."""

    def __init__(self, credentials: HuntressCredentials, http_client: httpx.AsyncClient | None = None):
        self._credentials = credentials
        self._http = http_client
        self.base_url = API_BASE_URL

    def _headers(self) -> dict[str, str]:
        pair = f"{self._credentials.api_key}:{self._credentials.api_secret}".encode()
        return {"Authorization": "Basic " + base64.b64encode(pair).decode(), "Accept": "application/json"}

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return (await self._send("GET", path, params=params))[0]

    async def post(self, path: str, body: Any = None) -> Any:
        return (await self._send("POST", path, body=body))[0]

    async def put(self, path: str, body: Any = None) -> Any:
        return (await self._send("PUT", path, body=body))[0]

    async def patch(self, path: str, body: Any = None) -> Any:
        return (await self._send("PATCH", path, body=body))[0]

    async def delete(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return (await self._send("DELETE", path, params=params))[0]

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        read_only: bool = False,
        **_unused: Any,
    ) -> Any:
        """Generic call for spec-generated tools; paths come from the spec ("/v1/...").

        ``read_only`` marks a query that needs POST (the SIEM query): it may be retried like a GET.
        """
        if not path.startswith("/v1/"):
            raise ValueError("path must start with /v1/")
        return (await self._send(method, path[len("/v1/"):], params=params, body=json_body, read_only=read_only))[0]

    async def _send(
        self, method: str, path: str, params: dict[str, Any] | None = None, body: Any = None, read_only: bool = False
    ) -> tuple[Any, httpx.Response]:
        http = self._http or _get_shared_http_client()
        url = f"{self.base_url}/{path.lstrip('/')}"
        query = {k: _param_value(v) for k, v in (params or {}).items() if v is not None}
        headers = self._headers()
        started = time.monotonic()
        attempt = 0
        while True:
            t0 = time.monotonic()
            resp: httpx.Response | None = None
            error: HuntressError | None = None
            exc: Exception | None = None
            try:
                resp = await http.request(method, url, params=query, json=body, headers=headers, follow_redirects=False)
                status = resp.status_code
            except httpx.TimeoutException as e:
                exc, status, error = e, 0, HuntressError(0, f"Timed out calling Huntress ({method} {path})")
            except httpx.RequestError as e:
                exc, status, error = e, 0, HuntressError(0, f"Network error calling Huntress ({method} {path}): {type(e).__name__}")

            logger.info(
                "huntress_api method=%s path=%s status=%s ms=%d attempt=%d remaining=%s",
                method, path, status, (time.monotonic() - t0) * 1000, attempt,
                resp.headers.get("X-RateLimit-Remaining") if resp is not None else "-",
            )

            # A change is sent once: after a timeout or a 5xx Huntress may already have done it.
            write = method != "GET" and not read_only
            retryable = not write and (status in (0, 429) or status >= 500)
            if retryable and attempt < _MAX_RETRIES:
                delay = _retry_delay(resp, attempt)
                if time.monotonic() - started + delay < _CALL_BUDGET_SECONDS:
                    attempt += 1
                    await asyncio.sleep(delay)
                    continue
            if error is not None:
                if write:
                    raise _write_error(0, sent=not isinstance(exc, _NOT_SENT)) from exc
                raise error
            assert resp is not None
            # An unfollowed redirect is no confirmation either.
            if write and resp.status_code == 429:
                raise _rate_limited(_error_message(resp, path))
            if resp.status_code >= 400 or (write and resp.status_code >= 300):
                if write and (resp.status_code >= 500 or resp.status_code == 408 or resp.status_code < 400):
                    raise _write_error(resp.status_code, detail=_error_message(resp, path))
                raise HuntressError(resp.status_code, _error_message(resp, path), write=write)
            if not resp.content or not resp.content.strip():
                if write and resp.status_code != 204:  # the API answers a change with a record; nothing at all proves nothing
                    raise _write_error(resp.status_code, detail="empty answer")
                return None, resp
            try:
                return resp.json(), resp
            except ValueError:
                if write:
                    raise _write_error(resp.status_code, detail="answer is not JSON") from None
                return {"raw_response": resp.text[:2000]}, resp


def _param_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _retry_delay(resp: httpx.Response | None, attempt: int) -> float:
    if resp is not None:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return max(0.0, min(float(retry_after), _MAX_BACKOFF_SECONDS))
            except ValueError:
                pass
    return min(float(2**attempt), _MAX_BACKOFF_SECONDS)


def _error_message(resp: httpx.Response, path: str) -> str:
    fallback = f"Huntress returned HTTP {resp.status_code} for {path}"
    try:
        payload = resp.json()
    except ValueError:
        text = resp.text.strip()
        if text.lower().startswith("<"):
            return fallback  # an HTML error page, not useful to the agent
        return f"{fallback}: {text[:300]}" if text else fallback
    if isinstance(payload, dict):
        message = payload.get("error") or payload.get("message") or payload.get("errors")
        if isinstance(message, dict):
            message = "; ".join(f"{k} {', '.join(map(str, v)) if isinstance(v, list) else v}" for k, v in message.items())
        elif isinstance(message, list):
            message = "; ".join(map(str, message))
        if message:
            return f"{fallback}: {str(message)[:500]}"
    return fallback
