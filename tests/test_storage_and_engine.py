"""Тесты SQLite-репозитория, миграций, сортировки по ЗП, экранирования LIKE, очистки и MonitoringEngine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from app.config import Settings
from app.core.engine import MonitoringEngine
from app.core.models import Vacancy
from app.storage import Storage


class TestStorageAndEngine(unittest.IsolatedAsyncioTestCase):
    async def test_seed_cross_dedup_salary_sort_like_escape_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(keywords=["python"], exclude=[], cities=[], usd_rate=40.0)
            st = Storage(Path(tmp) / "test.db")
            await st.connect(cfg)
            try:
                # 1. Первый прогон с 0 вакансий не проглатывает следующую новую
                seeded, fresh = await st.filter_new([], source="workua", cfg=cfg)
                self.assertTrue(seeded)
                self.assertEqual(fresh, [])

                seeded_r, _ = await st.filter_new([], source="rabota", cfg=cfg)
                self.assertTrue(seeded_r)

                v1 = Vacancy(
                    source="workua",
                    id="1",
                    title="Python 100% Dev",
                    url="https://work.ua/jobs/1/",
                    company="NDA Co",
                    salary="40 000 грн",
                )
                v2 = Vacancy(
                    source="workua",
                    id="2",
                    title="Python_Senior_Lead",
                    url="https://work.ua/jobs/2/",
                    company="Other Co",
                    salary="$2 000",  # 80 000 грн при курсе 40
                )
                v_dup = Vacancy(
                    source="rabota",
                    id="99",
                    title="Python 100% Dev",
                    url="https://robota.ua/vacancy/99",
                    company="NDA Co",
                )

                _, fresh_w = await st.filter_new([v1, v2], source="workua", cfg=cfg)
                self.assertEqual(len(fresh_w), 2)

                # Кросс-сайт дубль отсеивается
                _, fresh_r = await st.filter_new([v_dup], source="rabota", cfg=cfg)
                self.assertEqual(len(fresh_r), 0)

                # Сортировка по зарплате (USD 2000 = 80000 > 40000 грн)
                by_sal, total = await st.list_vacancies(sort="salary_desc")
                self.assertEqual(total, 2)
                self.assertEqual(by_sal[0]["key"], "workua:2")
                self.assertEqual(by_sal[1]["key"], "workua:1")

                # Проверка экранирования спецсимволов SQL LIKE ('%' и '_')
                items_pct, n_pct = await st.list_vacancies(q="100%")
                self.assertEqual(n_pct, 1)
                self.assertEqual(items_pct[0]["key"], "workua:1")

                items_us, n_us = await st.list_vacancies(q="Python_Senior")
                self.assertEqual(n_us, 1)
                self.assertEqual(items_us[0]["key"], "workua:2")

                # JSON-сохранение настроек и обратная совместимость с CSV + отрицательный chat_id
                await st.save_pref("chat_id", "-100987654321")
                await st.save_pref("cities", "Киев, удалённо")  # старый CSV формат
                await st.update_and_save_settings({"keywords": ["python developer", "c#, .net"]}, cfg)

                cfg2 = Settings(chat_id=0)
                await st.apply_to_settings(cfg2)
                self.assertEqual(cfg2.chat_id, -100987654321)
                self.assertEqual(cfg2.cities, ["Киев", "удалённо"])
                self.assertEqual(cfg2.keywords, ["python developer", "c#, .net"])

                # Автоочистка старых записей сохраняет saved и CRM-записи
                await st.toggle_saved("workua:1")
                await st.db.execute("UPDATE seen SET first_seen = '2020-01-01 00:00:00'")
                await st.db.commit()
                deleted = await st.prune_old_seen(days=30)
                self.assertEqual(deleted, 1)  # workua:2 удалена, workua:1 (saved) осталась
                self.assertIsNotNone(await st.get_vacancy("workua:1"))
                self.assertIsNone(await st.get_vacancy("workua:2"))
            finally:
                await st.close()

    async def test_engine_flood_budget_and_event_bus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(
                chat_id=12345,
                keywords=["python"],
                exclude=[],
                cities=[],
                max_send_per_cycle=2,
                tg_pause=0.0,
            )
            st = Storage(Path(tmp) / "eng.db")
            await st.connect(cfg)
            try:
                await st.filter_new([], source="olx", cfg=cfg)
                engine = MonitoringEngine(storage=st, fetcher=AsyncMock(), cfg=cfg)
                delivered: list[str] = []

                async def fake_deliver(v: Vacancy) -> bool:
                    delivered.append(v.dedup_id)
                    return True

                engine.deliver_vacancy = fake_deliver
                sub_q = engine.events.subscribe()

                class FakeParser:
                    SOURCE = "olx"
                    NAME = "OLX"

                batch = [
                    Vacancy(source="olx", id=str(i), title=f"Python #{i}", url=f"https://olx.ua/{i}")
                    for i in range(5)
                ]
                sub_rep = await engine._process_source(
                    FakeParser(),  # type: ignore[arg-type]
                    batch,
                    None,
                    force=True,
                    send_budget=2,
                    has_delivery=True,
                )
                self.assertEqual(sub_rep.sent, 2)
                self.assertEqual(sub_rep.queued, 3)
                self.assertEqual(len(delivered), 2)
                self.assertEqual(await st.count_pending(), 3)

                engine.set_paused(True)
                ev = sub_q.get_nowait()
                self.assertEqual(ev["type"], "state_changed")
                engine.events.unsubscribe(sub_q)
            finally:
                await st.close()
