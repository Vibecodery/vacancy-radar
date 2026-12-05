"""Асинхронный HTTP-клиент с per-host паузами, ретраями и кешируемым curl_cffi fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from contextlib import suppress
from typing import Any
from urllib.parse import urlparse

import httpx

log = logging.getLogger("vacancy.http")


class SiteError(RuntimeError):
    """Сайт не отдал корректный ответ после всех повторных попыток."""


USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
)


def _retry_after_delay(headers: Any, default: float) -> float:
    raw = headers.get("retry-after") or headers.get("Retry-After") if headers else None
    if not raw:
        return default
    try:
        return min(max(float(str(raw).strip()), 1.0), 60.0)
    except ValueError:
        return default


class Fetcher:
    """Асинхронный клиент с per-host rate-limiter и TLS-impersonation обходом антиботов."""

    def __init__(self, timeout: float = 25.0, max_attempts: int = 4):
        self._timeout = float(timeout)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout, connect=min(10.0, self._timeout)),
            follow_redirects=True,
        )
        self._max_attempts = max(1, max_attempts)
        self._cffi_ready: bool | None = None
        self._cffi_session: Any = None
        self._cffi_hosts: set[str] = set()
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_next_at: dict[str, float] = {}

    async def __aenter__(self) -> "Fetcher":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()
        session = self._cffi_session
        self._cffi_session = None
        if session is not None:
            with suppress(Exception):
                result = session.close()
                if hasattr(result, "__await__"):
                    await result

    def _headers(
        self,
        *,
        referer: str = "",
        accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        include_ua: bool = True,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        h: dict[str, str] = {
            "Accept": accept,
            "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.6",
        }
        if include_ua:
            h["User-Agent"] = random.choice(USER_AGENTS)
        if referer:
            h["Referer"] = referer
        if extra:
            h.update(extra)
        return h

    async def _pace_host(self, host: str) -> None:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            wait = self._host_next_at.get(host, 0.0) - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_next_at[host] = time.monotonic() + random.uniform(0.55, 1.35)

    async def get(
        self,
        url: str,
        *,
        referer: str = "",
        accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        headers: dict[str, str] | None = None,
    ) -> str:
        return await self._request("GET", url, referer=referer, accept=accept, headers=headers)

    async def get_json(self, url: str, *, referer: str = "", headers: dict[str, str] | None = None) -> Any:
        text = await self.get(url, referer=referer, accept="application/json, text/plain, */*", headers=headers)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise SiteError(f"Ответ {url} не является JSON: {str(exc)[:80]}") from exc

    async def post(
        self,
        url: str,
        json_body: Any,
        *,
        referer: str = "",
        accept: str = "application/json, text/plain, */*",
        headers: dict[str, str] | None = None,
    ) -> str:
        return await self._request("POST", url, json_body=json_body, referer=referer, accept=accept, headers=headers)

    async def post_json(
        self,
        url: str,
        json_body: Any,
        *,
        referer: str = "",
        headers: dict[str, str] | None = None,
    ) -> Any:
        text = await self.post(url, json_body, referer=referer, headers=headers)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise SiteError(f"Ответ {url} не является JSON: {str(exc)[:80]}") from exc

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        referer: str = "",
        accept: str = "text/html",
        headers: dict[str, str] | None = None,
    ) -> str:
        host = urlparse(url).netloc.casefold()
        await self._pace_host(host)

        last_exc: Exception | None = None
        last_status: int | None = None

        for attempt in range(1, self._max_attempts + 1):
            use_cffi = host in self._cffi_hosts and self._cffi_ready is not False
            sender = self._send_cffi if use_cffi else self._send_httpx
            status, body, resp_headers, exc = await sender(
                method, url, json_body=json_body, referer=referer, accept=accept, headers=headers
            )

            if exc is not None:
                last_exc = exc
                log.debug("%s %s ошибка сети (попытка %d/%d): %s", method, url, attempt, self._max_attempts, exc)
                await asyncio.sleep(1.5 * attempt)
                continue

            if status == 200 and body is not None:
                return body

            last_status = status

            if status in (403, 401, 429):
                if not use_cffi and self._cffi_ready is not False:
                    c_status, c_body, c_headers, c_exc = await self._send_cffi(
                        method, url, json_body=json_body, referer=referer, accept=accept, headers=headers
                    )
                    if c_status == 200 and c_body is not None:
                        if host not in self._cffi_hosts:
                            self._cffi_hosts.add(host)
                            log.info("Хост %s переключён на curl_cffi(impersonate='chrome')", host)
                        return c_body
                    if c_exc is not None:
                        last_exc = c_exc
                    elif c_status is not None:
                        last_status = c_status
                        resp_headers = c_headers
                        if c_status not in (401, 403, 429, 500, 502, 503, 504):
                            raise SiteError(f"HTTP {c_status} от {url}")

                log.warning("%s %s -> HTTP %s (попытка %d/%d)", method, url, last_status, attempt, self._max_attempts)
                delay = _retry_after_delay(resp_headers, 2.0 * attempt) if status == 429 else 2.0 * attempt
                await asyncio.sleep(delay)
                continue

            if status in (500, 502, 503, 504):
                log.warning("%s %s -> HTTP %d (попытка %d/%d)", method, url, status, attempt, self._max_attempts)
                await asyncio.sleep(2.0 * attempt)
                continue

            raise SiteError(f"HTTP {status} от {url}")

        detail = str(last_exc) if last_exc else f"HTTP {last_status}"
        raise SiteError(f"Сайт не отвечает после {self._max_attempts} попыток: {url} ({detail})")

    async def _send_httpx(
        self,
        method: str,
        url: str,
        *,
        json_body: Any,
        referer: str,
        accept: str,
        headers: dict[str, str] | None,
    ) -> tuple[int | None, str | None, Any, Exception | None]:
        req_headers = self._headers(referer=referer, accept=accept, include_ua=True, extra=headers)
        try:
            resp = (
                await self._client.post(url, headers=req_headers, json=json_body)
                if method == "POST"
                else await self._client.get(url, headers=req_headers)
            )
            return resp.status_code, resp.text, resp.headers, None
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return None, None, None, exc

    async def _ensure_cffi(self) -> Any | None:
        if self._cffi_ready is False:
            return None
        if self._cffi_ready is None:
            try:
                import curl_cffi  # noqa: F401

                self._cffi_ready = True
            except Exception:
                self._cffi_ready = False
                log.info("curl_cffi не установлен — работаю на чистом httpx.")
                return None

        if self._cffi_session is None:
            from curl_cffi import requests as cffi_requests

            self._cffi_session = cffi_requests.AsyncSession(impersonate="chrome")
        return self._cffi_session

    async def _send_cffi(
        self,
        method: str,
        url: str,
        *,
        json_body: Any,
        referer: str,
        accept: str,
        headers: dict[str, str] | None,
    ) -> tuple[int | None, str | None, Any, Exception | None]:
        session = await self._ensure_cffi()
        if session is None:
            return None, None, None, None
        req_headers = self._headers(referer=referer, accept=accept, include_ua=False, extra=headers)
        try:
            resp = (
                await session.post(url, headers=req_headers, json=json_body, timeout=self._timeout)
                if method == "POST"
                else await session.get(url, headers=req_headers, timeout=self._timeout)
            )
            return resp.status_code, resp.text, resp.headers, None
        except Exception as exc:
            return None, None, None, exc
