"""
Read-only client for the Upya Manage API (https://data.upya.io/api/v1).

Reference: https://developer.upya.io/ (OpenAPI snapshot in docs/upya-openapi-v1.yaml).

Safety boundary
---------------
Upya exposes many write endpoints (pay-off, write-off, add payment, bonus
days, change deal, asset sync...). Tenga must not call any of them without
explicit business authorisation, so this client deliberately offers only:

  * search(collection, ...)  -> POST /<collection>/search   (read)
  * count(collection, ...)   -> POST /<collection>/count    (read)
  * get(collection, number)  -> GET  /<collection>/<number> (read)

and refuses any collection that is not on the read allowlist. The POSTs above
are documented by Upya as searches; they do not change data.

Pagination: every search is paged with page (from 1) and perPage (max 5000);
the answer carries paging.pages. iter_search() walks every page so the whole
authorised portfolio is retrieved, not just the first page.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import quote

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

READ_COLLECTIONS = {
    "clients": "clientNumber",
    "contracts": "contractNumber",
    "assets": "serialNumber",
    "payments": None,
    "schedules": None,
    "agents": None,
    "products": None,
    "deals": None,
    "commissions": None,
    "contract-events": None,
    "asset-events": None,
}
GETTABLE = {"clients", "contracts", "assets"}
MAX_PER_PAGE = 5000
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class UpyaError(Exception):
    """Base error. Messages are safe to show to HQ operators (no secrets)."""

    def __init__(self, message: str, *, status: int | None = None, request_id: str = "", code: str = ""):
        super().__init__(message)
        self.status = status
        self.request_id = request_id
        self.code = code


class UpyaNotConfigured(UpyaError):
    pass


class UpyaAuthError(UpyaError):
    pass


class UpyaUnavailable(UpyaError):
    pass


@dataclass
class Page:
    data: list[dict]
    page: int
    pages: int
    total: int


def manage_configured() -> bool:
    return bool(
        getattr(settings, "UPYA_MANAGE_BASE_URL", "")
        and getattr(settings, "UPYA_MANAGE_USERNAME", "")
        and getattr(settings, "UPYA_MANAGE_PASSWORD", "")
    )


class UpyaManageClient:
    def __init__(self, session: requests.Session | None = None, *, max_retries: int = 4, sleep=time.sleep):
        base = str(getattr(settings, "UPYA_MANAGE_BASE_URL", "https://data.upya.io")).rstrip("/")
        # Settings historically held the host only; the v1 API lives under /api/v1.
        self.base_url = base if base.endswith("/api/v1") else f"{base}/api/v1"
        self.username = getattr(settings, "UPYA_MANAGE_USERNAME", "")
        self.password = getattr(settings, "UPYA_MANAGE_PASSWORD", "")
        self.timeout = (
            float(getattr(settings, "UPYA_CONNECT_TIMEOUT", 5)),
            float(getattr(settings, "UPYA_READ_TIMEOUT", 10)) * 3,  # portfolio pages are larger than gateway lookups
        )
        self.session = session or requests.Session()
        self.max_retries = max_retries
        self._sleep = sleep
        self.requests_made = 0

    # ── transport ────────────────────────────────────────────────────────────
    def _request(self, method: str, path: str, **kwargs) -> dict:
        if not manage_configured():
            raise UpyaNotConfigured("Upya Manage credentials are not configured.")
        url = f"{self.base_url}{path}"
        attempt = 0
        while True:
            attempt += 1
            started = time.monotonic()
            try:
                response = self.session.request(
                    method,
                    url,
                    # UTF-8, as browsers send it: requests would otherwise use latin-1 for text.
                    auth=(self.username.encode(), self.password.encode()),
                    timeout=self.timeout,
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                    **kwargs,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt <= self.max_retries:
                    self._backoff(attempt, None)
                    continue
                raise UpyaUnavailable("Upya did not respond in time.") from exc
            finally:
                self.requests_made += 1
                logger.info("upya_manage_request method=%s path=%s attempt=%d latency_ms=%d",
                            method, path, attempt, int((time.monotonic() - started) * 1000))

            request_id = response.headers.get("X-Request-Id", "")
            if response.status_code in RETRYABLE_STATUS and attempt <= self.max_retries:
                self._backoff(attempt, response.headers.get("Retry-After"))
                continue
            if response.status_code == 401:
                raise UpyaAuthError("Upya rejected the Manage credentials, or API access is not enabled for this account.",
                                    status=401, request_id=request_id, code="AUTHENTICATION")
            if response.status_code == 403:
                raise UpyaAuthError("The Upya user lacks permission for this data.", status=403,
                                    request_id=request_id, code="PERMISSION")
            if not response.ok:
                code = ""
                try:
                    code = (response.json().get("error") or {}).get("code", "")
                except ValueError:
                    pass
                raise UpyaUnavailable(f"Upya returned HTTP {response.status_code}.", status=response.status_code,
                                      request_id=request_id, code=code)
            try:
                return response.json()
            except ValueError as exc:
                raise UpyaUnavailable("Upya returned an unreadable response.", request_id=request_id) from exc

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        delay = None
        if retry_after:
            try:
                delay = min(float(retry_after), 60.0)
            except ValueError:
                delay = None
        if delay is None:
            delay = min(2 ** attempt, 30) + random.uniform(0, 0.5)
        self._sleep(delay)

    # ── read API ─────────────────────────────────────────────────────────────
    @staticmethod
    def _check(collection: str) -> None:
        if collection not in READ_COLLECTIONS:
            raise ValueError(f"'{collection}' is not an allowed read-only Upya collection.")

    def search_page(self, collection: str, query: dict | None = None, *, page: int = 1,
                    per_page: int = 1000, select: str | None = None) -> Page:
        self._check(collection)
        body: dict[str, Any] = {"query": query or {}, "page": page, "perPage": max(1, min(per_page, MAX_PER_PAGE))}
        if select:
            body["select"] = select
        raw = self._request("POST", f"/{collection}/search", json=body)
        if isinstance(raw, list):  # tolerate an unpaged list answer
            return Page(data=raw, page=1, pages=1, total=len(raw))
        data = raw.get("data") or []
        paging = raw.get("paging") or {}
        if not isinstance(data, list):
            raise UpyaUnavailable("Upya search answer had an unexpected shape.")
        return Page(
            data=data,
            page=int(paging.get("page") or page),
            pages=int(paging.get("pages") or 1),
            total=int(paging.get("total") or len(data)),
        )

    def iter_search(self, collection: str, query: dict | None = None, *, per_page: int = 1000,
                    select: str | None = None) -> Iterator[Page]:
        page = 1
        while True:
            result = self.search_page(collection, query, page=page, per_page=per_page, select=select)
            yield result
            if page >= result.pages or not result.data:
                return
            page += 1

    def count(self, collection: str, query: dict | None = None) -> int:
        self._check(collection)
        raw = self._request("POST", f"/{collection}/count", json={"query": query or {}})
        if isinstance(raw, dict):
            for key in ("count", "total", "data"):
                if isinstance(raw.get(key), int):
                    return raw[key]
        if isinstance(raw, int):
            return raw
        raise UpyaUnavailable("Upya count answer had an unexpected shape.")

    def get(self, collection: str, number: str) -> dict:
        self._check(collection)
        if collection not in GETTABLE:
            raise ValueError(f"Upya '{collection}' cannot be fetched by number.")
        raw = self._request("GET", f"/{collection}/{quote(str(number), safe='')}")
        return raw.get("data", raw) if isinstance(raw, dict) else raw
