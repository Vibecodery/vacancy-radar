"""CLI-диагностика парсеров без запуска Telegram-бота.

    python smoke.py         — проверка с настройками из .env
    python smoke.py --db    — с учётом настроек, сохранённых в SQLite
"""

from __future__ import annotations

import asyncio
import logging
import sys

from app.config import settings
from app.core.filters import allowed
from app.core.http import Fetcher
from app.parsers import PARSERS
from app.storage import Storage

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore", "vacancy.http"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    blocked: set[str] = set()
    use_db = "--db" in sys.argv[1:]
    if use_db and settings.db_path.exists():
        storage = Storage(settings.db_path)
        await storage.connect(settings)
        await storage.apply_to_settings(settings)
        blocked = await storage.get_blocked_company_norms()
        await storage.close()
        print(f"Режим: .env + сохранённые настройки из {settings.db_path}")
    else:
        print("Режим: только .env (добавьте --db чтобы учесть настройки из SQLite)")

    print("Ключевые слова:", settings.keywords)
    print("Исключения:    ", settings.exclude)
    print("Города:        ", settings.cities)
    print("Зарплата от:   ", settings.salary_min or "не важно")
    print("Занятость:     ", settings.employment or "любая")
    print("Источники:     ", settings.enabled_sources)
    print(f"Фильтры сайтов: no_experience={settings.no_experience}, disability={settings.disability}")

    active = [p for p in PARSERS if p.SOURCE in settings.enabled_sources]
    async with Fetcher(timeout=settings.timeout) as fetcher:
        results = await asyncio.gather(
            *(parser.parse(fetcher, settings) for parser in active),
            return_exceptions=True,
        )

    for parser, res in zip(active, results):
        print("\n" + "=" * 60)
        if isinstance(res, Exception):
            print(f"[{parser.NAME}] ОШИБКА: {type(res).__name__}: {res}")
            continue
        passing = [v for v in res if allowed(v, settings, blocked_companies=blocked)]
        print(f"[{parser.NAME}] собрано: {len(res)} | по фильтрам: {len(passing)}")
        for vac in passing[:5]:
            city_txt = vac.city or "—"
            if vac.remote and "удален" not in city_txt.casefold() and "дистанц" not in city_txt.casefold():
                city_txt += " · remote"
            print(
                "  •", vac.title,
                "|", vac.company or "—",
                "|", city_txt,
                "|", vac.salary or "—",
                "|", vac.published or "—",
            )
            if vac.employment:
                print("    📋", vac.employment)
            print("    🔗", vac.url)


if __name__ == "__main__":
    asyncio.run(main())
