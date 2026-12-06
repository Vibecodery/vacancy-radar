"""Тесты Web-дашборда (REST API, WEB_TOKEN защита, CSV экспорт) и Telegram UI."""

from __future__ import annotations

import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer

from app.bot import views
from app.bot.callbacks import split_csv_args
from app.bot.notifier import MAX_MESSAGE_LEN, format_message, vacancy_markup
from app.bot.runner import VacancyBot
from app.config import Settings
from app.core.engine import MonitoringEngine
from app.core.models import Vacancy
from app.storage import Storage
from app.web import WebDashboard
from app.web.auth import verify_telegram_init_data


class TestWebAndBotUI(unittest.IsolatedAsyncioTestCase):
    def test_format_message_and_csv_args(self) -> None:
        v = Vacancy(
            source="workua",
            id="1",
            title="Python & Django <Senior/Middle> " + "Developer " * 20,
            url="https://www.work.ua/jobs/1/",
            company="A & B <Corp> " + "LLC " * 30,
            city="Київ",
            salary="50 000 – 80 000 грн",
            description="Snowflake & FastAPI",
            remote=True,
        )
        msg = format_message(v)
        self.assertLessEqual(len(msg), MAX_MESSAGE_LEN)
        self.assertEqual(msg.count("<b>"), msg.count("</b>"))
        self.assertNotIn("<Senior", msg)
        self.assertIn("&amp;", msg)
        kb = vacancy_markup(v, saved=True, stage="applied")
        self.assertEqual(len(kb.inline_keyboard), 3)

        self.assertEqual(
            split_csv_args("python developer, data engineer; Кривой Рог"),
            ["python developer", "data engineer", "Кривой Рог"],
        )

    async def test_web_api_auth_crm_sort_and_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(
                chat_id=777,
                keywords=["python"],
                exclude=[],
                cities=[],
                web_token="secret123",
            )
            st = Storage(Path(tmp) / "web.db")
            await st.connect(cfg)
            try:
                await st.filter_new([], source="workua", cfg=cfg)
                v = Vacancy(
                    source="workua",
                    id="555",
                    title="Middle Python Backend",
                    url="https://www.work.ua/jobs/555/",
                    company="CoolTech",
                    city="Київ",
                    salary="70 000 грн",
                    description="FastAPI + Postgres",
                    remote=True,
                )
                await st.filter_new([v], source="workua", cfg=cfg)

                engine = MonitoringEngine(storage=st, fetcher=AsyncMock(), cfg=cfg)
                bot_app = VacancyBot(storage=st, fetcher=engine.fetcher, cfg=cfg, engine=engine)

                home_txt, home_kb = await bot_app.ui.render_home()
                self.assertIn("Панель Vacancy Radar", home_txt)
                self.assertGreaterEqual(len(home_kb.inline_keyboard), 6)

                # Проверка постоянной нижней клавиатуры и всех экранов inline-кнопок (<= 64 байт)
                dock = views.main_reply_keyboard()
                dock_labels = [btn.text for row in dock.keyboard for btn in row]
                self.assertIn(views.BTN_FILTERS, dock_labels)
                self.assertIn(views.BTN_SEARCH, dock_labels)
                self.assertIn(views.BTN_CHECK, dock_labels)
                self.assertIn(views.BTN_CRM, dock_labels)

                # Проверка RU/UK Unicode поиска по базе и экрана результатов Telegram
                v_uk = Vacancy(
                    source="olx",
                    id="556",
                    title="Продавець-консультант у магазин Аврора",
                    url="https://www.olx.ua/d/obyavlenie/rabota/556.html",
                    company="Аврора",
                    city="Запоріжжя",
                    salary="18 000 грн",
                )
                await st.filter_new([v_uk], source="olx", cfg=cfg)
                found_ru, cnt_ru = await st.list_vacancies(tab="all", q="продавец")
                self.assertEqual(cnt_ru, 1)
                self.assertEqual(found_ru[0]["key"], "olx:556")
                found_and, cnt_and = await st.list_vacancies(tab="all", q="продавец аврора")
                self.assertEqual(cnt_and, 1)
                srch_txt, srch_kb = await bot_app.ui.render_search("продавец", 0)
                self.assertIn("найдено <b>1</b>", srch_txt)
                self.assertIn("Аврора", srch_txt)

                for _, kb in (
                    (home_txt, home_kb),
                    (srch_txt, srch_kb),
                    bot_app.ui.render_filters(),
                    bot_app.ui.render_employment(),
                    bot_app.ui.render_template(),
                    bot_app.ui.render_quiet(),
                    bot_app.ui.render_cities(),
                    bot_app.ui.render_salary(),
                    bot_app.ui.render_sources(),
                    await bot_app.ui.render_saved(0),
                    await bot_app.ui.render_crm(0),
                    await bot_app.ui.render_blacklist(),
                    await bot_app.ui.render_stats(),
                ):
                    for row in kb.inline_keyboard:
                        for btn in row:
                            if btn.callback_data is not None:
                                self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)

                dash = WebDashboard(engine=engine)
                async with TestClient(TestServer(dash.build_app())) as client:
                    # HTML статика отдаётся, а /api/* требует токен
                    r_idx = await client.get("/")
                    self.assertEqual(r_idx.status, 200)
                    self.assertEqual(r_idx.headers.get("X-Content-Type-Options"), "nosniff")

                    r_unauth = await client.get("/api/state")
                    self.assertEqual(r_unauth.status, 401)

                    headers = {"X-Web-Token": "secret123"}
                    r_state = await client.get("/api/state", headers=headers)
                    self.assertEqual(r_state.status, 200)
                    st_json = await r_state.json()
                    self.assertEqual(st_json["stats"]["total"], 2)
                    self.assertNotIn("web_token", st_json["settings"])
                    self.assertTrue(st_json["settings"]["auth_enabled"])

                    # CRM + Заметка
                    r_crm = await client.post(
                        "/api/vacancies/workua:555/crm",
                        headers=headers,
                        json={"stage": "offer", "note": "Оффер $2500!"},
                    )
                    self.assertEqual(r_crm.status, 200)
                    self.assertEqual((await r_crm.json())["crm"]["offer"], 1)

                    # Экспорт CSV с UTF-8 BOM
                    r_csv = await client.get("/api/export.csv?tab=crm", headers=headers)
                    self.assertEqual(r_csv.status, 200)
                    csv_text = await r_csv.text()
                    self.assertTrue(csv_text.startswith("\ufeff"))
                    self.assertIn("CoolTech", csv_text)
                    self.assertIn("Оффер $2500!", csv_text)
            finally:
                await st.close()

    async def test_telegram_miniapp_initdata_auth_and_external_isolation(self) -> None:
        bot_token = "123456:TEST_BOT_TOKEN_SECRET"

        def _sign(user_id: int, auth_date: int | None = None) -> str:
            fields = {
                "auth_date": str(int(time.time()) if auth_date is None else auth_date),
                "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
                "user": json.dumps({"id": user_id, "first_name": "Alex"}, separators=(",", ":")),
            }
            dcs = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
            secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
            fields["hash"] = hmac.new(secret, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
            return urlencode(fields)

        valid_owner = _sign(777)
        valid_stranger = _sign(999)
        expired_owner = _sign(777, auth_date=int(time.time()) - 100000)

        self.assertIsNotNone(verify_telegram_init_data(valid_owner, bot_token, owner_chat_id=777))
        self.assertIsNone(verify_telegram_init_data(valid_stranger, bot_token, owner_chat_id=777))
        self.assertIsNone(verify_telegram_init_data(expired_owner, bot_token, owner_chat_id=777))
        self.assertIsNone(verify_telegram_init_data(valid_owner + "tamper", bot_token, owner_chat_id=777))

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(
                bot_token=bot_token,
                chat_id=777,
                web_token="",
                web_public_url="https://demo-app.trycloudflare.com",
            )
            st = Storage(Path(tmp) / "miniapp.db")
            await st.connect(cfg)
            try:
                engine = MonitoringEngine(storage=st, fetcher=AsyncMock(), cfg=cfg)
                bot_app = VacancyBot(storage=st, fetcher=engine.fetcher, cfg=cfg, engine=engine)

                # В панели Telegram должна появиться кнопка Mini App (WebAppInfo)
                home_txt, home_kb = await bot_app.ui.render_home()
                self.assertIn("https://demo-app.trycloudflare.com", home_txt)
                top_btn = home_kb.inline_keyboard[0][0]
                self.assertIsNotNone(top_btn.web_app)
                self.assertEqual(top_btn.web_app.url, "https://demo-app.trycloudflare.com")

                dash = WebDashboard(engine=engine)
                async with TestClient(TestServer(dash.build_app())) as client:
                    # 1. Прямой локальный запрос без прокси-заголовков и без WEB_TOKEN проходит
                    r_local = await client.get("/api/state")
                    self.assertEqual(r_local.status, 200)
                    self.assertNotIn("X-Frame-Options", r_local.headers)
                    self.assertIn("web.telegram.org", r_local.headers.get("Content-Security-Policy", ""))

                    # 2. Внешний запрос через Cloudflare туннель без initData и без WEB_TOKEN -> 401!
                    r_ext_unauth = await client.get("/api/state", headers={"Cf-Connecting-Ip": "1.2.3.4"})
                    self.assertEqual(r_ext_unauth.status, 401)

                    # 3. Внешний запрос от чужого незарегистрированного Telegram-аккаунта -> 403!
                    r_stranger = await client.get(
                        "/api/state",
                        headers={"Cf-Connecting-Ip": "1.2.3.4", "X-Telegram-Init-Data": valid_stranger},
                    )
                    self.assertEqual(r_stranger.status, 403)

                    # 4. Внешний запрос из Mini App владельца (валидный initData) -> 200 OK!
                    r_owner = await client.get(
                        "/api/state",
                        headers={"Cf-Connecting-Ip": "1.2.3.4", "X-Telegram-Init-Data": valid_owner},
                    )
                    self.assertEqual(r_owner.status, 200)
            finally:
                await st.close()

    async def test_multiuser_accounts_invites_tg_login_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(
                bot_token="123456:TEST_BOT_TOKEN_SECRET",
                chat_id=1001,
                cities=["Запорожье"],
                keywords=[],
                exclude=[],
                web_token="old_leaked_token",
            )
            st = Storage(Path(tmp) / "multi.db")
            await st.connect(cfg)
            try:
                engine = MonitoringEngine(storage=st, fetcher=AsyncMock(), cfg=cfg)
                dash = WebDashboard(engine=engine, bot_username="workuaresearchbot")
                async with TestClient(TestServer(dash.build_app())) as client:
                    # 1. Старый WEB_TOKEN через внешний Cloudflare-туннель больше НЕ пускает!
                    r_leaked = await client.get(
                        "/api/state",
                        headers={"Cf-Connecting-Ip": "5.6.7.8", "X-Web-Token": "old_leaked_token"},
                    )
                    self.assertEqual(r_leaked.status, 401)

                    # 2. Админ создаёт одноразовый инвайт (через локальный токен)
                    adm_h = {"X-Web-Token": "old_leaked_token"}
                    r_inv = await client.post("/api/admin/invites", headers=adm_h, json={"max_uses": 1})
                    self.assertEqual(r_inv.status, 200)
                    inv_code = (await r_inv.json())["invite"]["code"]

                    # 3. Друг регистрируется по инвайту извне -> сразу активен и получает cookie!
                    r_reg = await client.post(
                        "/api/auth/register",
                        headers={"Cf-Connecting-Ip": "9.9.9.9"},
                        json={
                            "display_name": "Друг из Сум",
                            "username": "sumy_friend",
                            "password": "secret99",
                            "invite_code": inv_code,
                        },
                    )
                    self.assertEqual(r_reg.status, 200)
                    reg_data = await r_reg.json()
                    self.assertFalse(reg_data["pending"])
                    self.assertEqual(reg_data["user"]["role"], "user")

                    # 4. Друг меняет СВОЙ город на Сумы — у админа остаётся Запорожье!
                    r_set = await client.post(
                        "/api/settings",
                        headers={"Cf-Connecting-Ip": "9.9.9.9"},
                        json={"cities": ["Сумы"], "no_cv": True},
                    )
                    self.assertEqual(r_set.status, 200)
                    self.assertEqual((await r_set.json())["settings"]["cities"], ["Сумы"])

                    # Обычный юзер НЕ может открыть админку -> 403
                    r_no_adm = await client.get("/api/admin/overview", headers={"Cf-Connecting-Ip": "9.9.9.9"})
                    self.assertEqual(r_no_adm.status, 403)

                    # Выходим из сессии друга и проверяем админа: у админа по-прежнему чистое Запорожье и no_cv=False!
                    await client.post("/api/auth/logout", headers={"Cf-Connecting-Ip": "9.9.9.9"})
                    r_adm_st = await client.get("/api/state", headers=adm_h)
                    adm_cfg = (await r_adm_st.json())["settings"]
                    self.assertEqual(adm_cfg["cities"], ["Запорожье"])
                    self.assertFalse(adm_cfg["no_cv"])

                    # 5. Регистрация БЕЗ инвайта -> статус pending, вход 403 до одобрения админом
                    r_pend = await client.post(
                        "/api/auth/register",
                        headers={"Cf-Connecting-Ip": "8.8.8.8"},
                        json={"display_name": "Новичок", "username": "newbie", "password": "pass1234"},
                    )
                    self.assertEqual(r_pend.status, 200)
                    self.assertTrue((await r_pend.json())["pending"])

                    r_blocked_login = await client.post(
                        "/api/auth/login",
                        headers={"Cf-Connecting-Ip": "8.8.8.8"},
                        json={"username": "newbie", "password": "pass1234"},
                    )
                    self.assertEqual(r_blocked_login.status, 403)

                    # Админ одобряет Новичка -> теперь вход работает
                    newbie = await st.get_user_by_username("newbie")
                    self.assertIsNotNone(newbie)
                    r_app = await client.post(
                        f"/api/admin/users/{newbie['id']}",
                        headers=adm_h,
                        json={"status": "active"},
                    )
                    self.assertEqual(r_app.status, 200)
                    r_ok_login = await client.post(
                        "/api/auth/login",
                        headers={"Cf-Connecting-Ip": "8.8.8.8"},
                        json={"username": "newbie", "password": "pass1234"},
                    )
                    self.assertEqual(r_ok_login.status, 200)

                    # 6. Вход в 1 тап через Telegram (start -> confirm in bot -> poll -> cookie!)
                    await client.post("/api/auth/logout", headers={"Cf-Connecting-Ip": "8.8.8.8"})
                    r_tg_s = await client.post("/api/auth/tg/start", headers={"Cf-Connecting-Ip": "7.7.7.7"})
                    self.assertEqual(r_tg_s.status, 200)
                    tg_code = (await r_tg_s.json())["code"]

                    r_poll1 = await client.get(f"/api/auth/tg/poll?code={tg_code}", headers={"Cf-Connecting-Ip": "7.7.7.7"})
                    self.assertEqual((await r_poll1.json())["status"], "pending")

                    # Админ подтверждает вход в боте
                    self.assertTrue(await st.resolve_tg_login_token(tg_code, st.admin_user_id, approved=True))
                    r_poll2 = await client.get(f"/api/auth/tg/poll?code={tg_code}", headers={"Cf-Connecting-Ip": "7.7.7.7"})
                    p2 = await r_poll2.json()
                    self.assertEqual(p2["status"], "approved")
                    self.assertEqual(p2["user"]["role"], "admin")

                    # Теперь cookie даёт доступ к админке даже извне!
                    r_adm_ext = await client.get("/api/admin/overview", headers={"Cf-Connecting-Ip": "7.7.7.7"})
                    self.assertEqual(r_adm_ext.status, 200)
                    self.assertEqual(len((await r_adm_ext.json())["users"]), 3)
            finally:
                await st.close()

    async def test_market_analytics_api_salary_cleaning_and_filters(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = Settings(
                db_path=Path(td) / "analytics.db",
                keywords=[],
                exclude=[],
                cities=["Запорожье"],
                web_token="an_tok",
                no_military=True,
                no_medical=True,
            )
            st = Storage(cfg.db_path)
            await st.connect(cfg)
            try:
                vacs = [
                    Vacancy(source="workua", id="1", title="Водій категорії B", company="Логіст", city="Запоріжжя", salary="25 000 – 35 000 грн", url="https://x/1"),
                    Vacancy(source="olx", id="2", title="Водій бензовоза", city="Запоріжжя", salary="40 000 - 900 000 грн. за місяць", url="https://x/2"),
                    Vacancy(source="rabota", id="3", title="Продавець-консультант", company="Рітейл", city="Запоріжжя", salary="18 000 – 22 000 грн", url="https://x/3"),
                    Vacancy(source="olx", id="4", title="Вантажник (щоденна оплата)", city="Запоріжжя", salary="800 - 1 300 грн. за місяць", url="https://x/4"),
                    Vacancy(source="olx", id="5", title="Стрілець в Сили ТрО ЗСУ", city="Запоріжжя", salary="30 000 - 190 000 грн. за місяць", url="https://x/5"),
                    Vacancy(source="workua", id="6", title="Фармацевт", company="Аптека АНЦ", city="Запоріжжя", salary="24 000 грн", url="https://x/6"),
                ]
                for src in ("workua", "rabota", "olx"):
                    await st.filter_new([], source=src, cfg=cfg)
                    src_vacs = [v for v in vacs if v.source == src]
                    if src_vacs:
                        await st.filter_new(src_vacs, source=src, cfg=cfg)
                engine = MonitoringEngine(st, fetcher=AsyncMock(), cfg=cfg)
                dash = WebDashboard(engine=engine)
                headers = {"X-Web-Token": "an_tok"}

                async with TestClient(TestServer(dash.build_app())) as client:
                    # По умолчанию уважает no_military=True & no_medical=True (остаются 4 гражданские)
                    r = await client.get("/api/analytics", headers=headers)
                    self.assertEqual(r.status, 200)
                    data = await r.json()
                    s = data["summary"]
                    self.assertEqual(s["total"], 4)
                    self.assertEqual(s["monthly_count"], 3)
                    self.assertEqual(s["daily_count"], 1)
                    # Середины: 30000, 40000 (900k опечатка отброшена!), 20000 -> медиана 30000, средняя 30000
                    self.assertEqual(s["median"], 30000)
                    self.assertEqual(s["avg"], 30000)
                    self.assertEqual(s["max"], 40000)
                    self.assertEqual(s["military_count"], 1)
                    self.assertEqual(s["medical_count"], 1)

                    # Если выключить оба фильтра — попадают все 6
                    r_all = await client.get("/api/analytics?exclude_military=0&exclude_medical=0", headers=headers)
                    d_all = await r_all.json()
                    self.assertEqual(d_all["summary"]["total"], 6)
            finally:
                await st.close()

    async def test_queue_more_dedup_on_rapid_clicks_and_show_all(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.bot.notifier import queue_action_markup

        # 1. Проверяем наличие кнопок «Показать 10», «Показать все (110)» и «Пропустить все»
        mk = queue_action_markup(110, 10, include_home=True)
        cbs = [btn.callback_data for row in mk.inline_keyboard for btn in row]
        self.assertIn("q:more", cbs)
        self.assertIn("q:all", cbs)
        self.assertIn("q:clear", cbs)

        with tempfile.TemporaryDirectory() as td:
            cfg = Settings(
                db_path=Path(td) / "queue.db",
                keywords=[],
                exclude=[],
                cities=[],
                max_send_per_cycle=5,
                tg_pause=0.0,
            )
            st = Storage(cfg.db_path)
            await st.connect(cfg)
            try:
                await st.filter_new([], source="workua", cfg=cfg)
                vacs = [
                    Vacancy(source="workua", id=str(i), title=f"Job #{i}", city="Запоріжжя", url=f"https://x/{i}")
                    for i in range(1, 16)
                ]
                await st.filter_new(vacs, source="workua", cfg=cfg)
                self.assertEqual(await st.count_pending(), 15)

                engine = MonitoringEngine(st, fetcher=AsyncMock(), cfg=cfg)
                bot_app = VacancyBot(storage=st, fetcher=engine.fetcher, cfg=cfg, engine=engine)
                bot_app.bot = AsyncMock()
                admin = await st.get_admin_user()
                self.assertIsNotNone(admin)

                delivered: list[str] = []

                async def fake_send(_bot, _chat_id, vac: Vacancy) -> bool:
                    await asyncio.sleep(0.02)
                    delivered.append(vac.dedup_id)
                    return True

                def make_cb(data: str):
                    msg = SimpleNamespace(
                        chat=SimpleNamespace(id=777),
                        edit_text=AsyncMock(),
                        delete=AsyncMock(),
                    )
                    return SimpleNamespace(data=data, message=msg, answer=AsyncMock())

                with patch("app.bot.callbacks.send_vacancy", side_effect=fake_send):
                    # 2. Имитируем 5 мгновенных повторных нажатий «Показать 5» подряд
                    clicks = [make_cb("q:more") for _ in range(5)]
                    await asyncio.gather(*(bot_app.ui._handle_queue_action(c, admin) for c in clicks))
                    # Ждём завершения фоновой задачи отправки
                    if bot_app._tasks:
                        await asyncio.gather(*list(bot_app._tasks))

                    # Должно отправиться ровно 5 УНИКАЛЬНЫХ карточек (без дублей!), 10 осталось
                    self.assertEqual(len(delivered), 5)
                    self.assertEqual(len(set(delivered)), 5)
                    self.assertEqual(await st.count_pending(), 10)
                    # Старое верхнее сообщение удалено, а свежий футер отправлен в самый низ
                    clicks[0].message.delete.assert_awaited()
                    self.assertGreaterEqual(bot_app.bot.send_message.await_count, 1)
                    # Повторные клики получили мгновенный ответ «уже отправляется»
                    busy_answers = [
                        c.answer.call_args[0][0]
                        for c in clicks
                        if c.answer.called and "уже отправляется" in c.answer.call_args[0][0]
                    ]
                    self.assertEqual(len(busy_answers), 4)

                    # 3. Теперь нажимаем «Показать все» — доотправляются все оставшиеся 10 без дублей
                    cb_all = make_cb("q:all")
                    await bot_app.ui._handle_queue_action(cb_all, admin)
                    if bot_app._tasks:
                        await asyncio.gather(*list(bot_app._tasks))

                    self.assertEqual(len(delivered), 15)
                    self.assertEqual(len(set(delivered)), 15)
                    self.assertEqual(await st.count_pending(), 0)
            finally:
                await st.close()
