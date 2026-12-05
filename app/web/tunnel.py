"""Автоматический HTTPS-туннель Cloudflare (cloudflared) для Telegram Mini App."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess

log = logging.getLogger("vacancy.tunnel")

TRYCF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)

_WINDOWS_PATHS = (
    Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
    Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
)


def find_cloudflared() -> str | None:
    found = shutil.which("cloudflared")
    if found:
        return found
    if os.name == "nt":
        for candidate in _WINDOWS_PATHS:
            if candidate.exists():
                return str(candidate)
    return None


class CloudflareTunnel:
    """Управляет дочерним процессом `cloudflared tunnel --url ...` для бесплатного HTTPS."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._drain_tasks: list[asyncio.Task] = []
        self.public_url: str = ""

    async def start(self, target_url: str, *, timeout: float = 20.0) -> str | None:
        binary = find_cloudflared()
        if not binary:
            log.warning("cloudflared не найден — Telegram Mini App не запущен (задайте WEB_PUBLIC_URL или установите cloudflared)")
            return None

        kwargs: dict = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            self._proc = await asyncio.create_subprocess_exec(
                binary,
                "tunnel",
                "--no-autoupdate",
                "--url",
                target_url,
                **kwargs,
            )
        except Exception as exc:
            log.warning("Не удалось запустить cloudflared: %s", exc)
            return None

        found_future: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        async def _drain(stream: asyncio.StreamReader | None) -> None:
            if stream is None:
                return
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not found_future.done():
                    m = TRYCF_URL_RE.search(text)
                    if m:
                        found_future.set_result(m.group(0))

        self._drain_tasks = [
            asyncio.create_task(_drain(self._proc.stderr), name="cloudflared-stderr"),
            asyncio.create_task(_drain(self._proc.stdout), name="cloudflared-stdout"),
        ]

        try:
            url = await asyncio.wait_for(found_future, timeout=timeout)
            self.public_url = url
            log.info("HTTPS-туннель Mini App запущен: %s -> %s", url, target_url)
            return url
        except asyncio.TimeoutError:
            log.warning("cloudflared не выдал HTTPS-ссылку за %.0f сек — отключаю туннель", timeout)
            await self.stop()
            return None
        except Exception as exc:
            log.warning("Ошибка запуска cloudflared: %s", exc)
            await self.stop()
            return None

    async def stop(self) -> None:
        proc = self._proc
        self._proc = None
        self.public_url = ""
        if proc is not None and proc.returncode is None:
            with suppress(Exception):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                with suppress(Exception):
                    proc.kill()
        for task in self._drain_tasks:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._drain_tasks.clear()
