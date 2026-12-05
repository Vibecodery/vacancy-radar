"""Автономная точка входа для локального Web-дашборда (без Telegram-токена).

Запуск:
    python web_server.py [--open]
    или двойной клик по start_web.bat
"""

from __future__ import annotations

import asyncio
import sys

from app.config import settings, setup_logging
from app.core.engine import MonitoringEngine
from app.core.http import Fetcher
from app.storage import Storage
from app.web import WebDashboard


async def main() -> None:
    open_browser = "--open" in sys.argv[1:]
    storage = Storage(settings.db_path)
    await storage.connect(settings)
    await storage.apply_to_settings(settings)
    fetcher = Fetcher(timeout=settings.timeout)
    engine = MonitoringEngine(storage=storage, fetcher=fetcher, cfg=settings)
    dashboard = WebDashboard(engine=engine)
    await dashboard.start(settings.web_host, settings.web_port, open_browser=open_browser)
    print(f"Web-дашборд открыт на http://{settings.web_host}:{settings.web_port} (Ctrl+C для выхода)")
    try:
        await asyncio.Event().wait()
    finally:
        await dashboard.stop()
        await fetcher.close()
        await storage.close()


if __name__ == "__main__":
    setup_logging()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Остановлено пользователем")
