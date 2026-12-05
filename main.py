"""Точка входа: Telegram-бот + MonitoringEngine + локальный Web-дашборд.

Запуск:
    python main.py [--open]
    или двойной клик по start.bat
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import os
from pathlib import Path
import sys

from app.bot.runner import VacancyBot
from app.config import settings, setup_logging
from app.core.http import Fetcher
from app.storage import Storage


@contextmanager
def single_instance_lock(lock_path: Path):
    """Не даёт запустить вторую копию бота одновременно (защита от конфликта Telegram getUpdates)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            if fh.tell() == 0 and os.fstat(fh.fileno()).st_size == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("already_running") from exc
        else:
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("already_running") from exc
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


async def main() -> None:
    open_browser = "--open" in sys.argv[1:]
    storage = Storage(settings.db_path)
    await storage.connect(settings)
    fetcher = Fetcher(timeout=settings.timeout)
    bot_service = VacancyBot(storage=storage, fetcher=fetcher, cfg=settings)
    await bot_service.run(open_browser=open_browser)


if __name__ == "__main__":
    setup_logging()
    lock_file = settings.db_path.parent / "bot.lock"
    try:
        with single_instance_lock(lock_file):
            asyncio.run(main())
    except RuntimeError as exc:
        if str(exc) == "already_running":
            if sys.stdout is not None:
                print("Vacancy Radar уже запущен! Закройте старое окно перед повторным запуском.")
            raise SystemExit(1)
        raise
    except KeyboardInterrupt:
        if sys.stdout is not None:
            print("Остановлено пользователем")
