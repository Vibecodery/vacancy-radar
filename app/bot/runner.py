"""Сервис Telegram-бота (мультипользовательский фасад поверх MonitoringEngine и WebDashboard)."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import html
import logging
from typing import Any

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo

from app.bot.callbacks import TelegramUI
from app.bot.commands import register_commands
from app.bot.notifier import send_overflow_notice, send_quiet_digest, send_vacancy
from app.config import Settings, settings as default_settings
from app.core.engine import MonitoringEngine
from app.core.http import Fetcher
from app.core.models import Vacancy
from app.parsers import PARSERS
from app.storage import Storage
from app.web.server import WebDashboard
from app.web.tunnel import CloudflareTunnel

log = logging.getLogger("vacancy.bot")


class VacancyBot:
    """Мультипользовательский фасад Telegram-бота поверх MonitoringEngine."""

    def __init__(
        self,
        storage: Storage,
        fetcher: Fetcher,
        cfg: Settings | None = None,
        engine: MonitoringEngine | None = None,
    ) -> None:
        self.storage = storage
        self.fetcher = fetcher
        self.cfg = cfg or default_settings
        self.engine = engine or MonitoringEngine(storage=storage, fetcher=fetcher, cfg=self.cfg)

        self.bot: Bot | None = None
        self.bot_username: str = ""
        self.dp = Dispatcher()
        self.router = Router()
        self._tasks: set[asyncio.Task] = set()
        self._web: WebDashboard | None = None
        self._tunnel: CloudflareTunnel | None = None

        # Подключаем мультипользовательские хуки доставки Telegram к движку
        self.engine.deliver_vacancy_to = self._deliver_vacancy_to
        self.engine.on_overflow_to = self._notify_overflow_to
        self.engine.on_morning_digest_to = self._notify_morning_to

        self.ui = TelegramUI(self)
        register_commands(self.router, self)
        self.ui.register(self.router)
        self.dp.include_router(self.router)

    @property
    def paused(self) -> bool:
        return self.engine.paused

    @paused.setter
    def paused(self, value: bool) -> None:
        self.engine.set_paused(value)

    def is_owner(self, message: Message) -> bool:
        if self.cfg.chat_id == 0:
            return False
        return message.chat.id == self.cfg.chat_id

    async def get_active_tg_user(self, telegram_id: int) -> dict[str, Any] | None:
        user = await self.storage.get_user_by_telegram(telegram_id)
        if user and user["status"] == "active":
            return user
        return None

    async def _deliver_vacancy_to(self, chat_id: int, vac: Vacancy) -> bool:
        if self.bot is None or chat_id == 0:
            return False
        return await send_vacancy(self.bot, chat_id, vac)

    async def _notify_overflow_to(self, chat_id: int, pending_count: int, batch_limit: int) -> None:
        if self.bot is not None and chat_id != 0:
            await send_overflow_notice(self.bot, chat_id, pending_count, batch_limit)

    async def _notify_morning_to(self, chat_id: int, pending_count: int, batch_limit: int) -> None:
        if self.bot is not None and chat_id != 0:
            await send_quiet_digest(self.bot, chat_id, pending_count, batch_limit)

    async def notify_admin_pending_user(self, user: dict[str, Any], extra_info: str = "") -> None:
        """Шлёт администратору заявку нового пользователя с кнопками Одобрить / Отклонить."""
        if self.bot is None:
            return
        admin = await self.storage.get_admin_user()
        admin_chat = int((admin and admin["telegram_id"]) or self.cfg.chat_id or 0)
        if not admin_chat:
            return
        uid = int(user["id"])
        name = html.escape(user.get("display_name") or user.get("username") or f"User #{uid}")
        details: list[str] = []
        if user.get("username"):
            details.append(f"логин: <code>{html.escape(user['username'])}</code>")
        if user.get("telegram_id"):
            details.append(f"TG ID: <code>{user['telegram_id']}</code>")
        if extra_info:
            details.append(html.escape(extra_info))
        meta = " · ".join(details)
        text = (
            "👤 <b>Новая заявка на доступ в Vacancy Radar</b>\n\n"
            f"Имя: <b>{name}</b>\n"
            + (f"{meta}\n" if meta else "")
            + "\nОдобрить этому пользователю личный профиль?"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Одобрить", callback_data=f"adm:approve:{uid}"),
                    InlineKeyboardButton(text="❌ Отклонить", callback_data=f"adm:reject:{uid}"),
                ],
                [InlineKeyboardButton(text="👑 Открыть админку", callback_data="ui:admin")],
            ]
        )
        try:
            await self.bot.send_message(admin_chat, text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception as exc:
            log.warning("Не удалось отправить админу заявку user=%d: %s", uid, exc)

    async def notify_user_approved(self, user: dict[str, Any]) -> None:
        """Уведомляет одобренного пользователя в Telegram и вешает ему Mini App + панель."""
        if self.bot is None or not user.get("telegram_id"):
            return
        chat_id = int(user["telegram_id"])
        await self.sync_miniapp_menu_button(chat_id=chat_id)
        try:
            from app.bot import views

            await self.bot.send_message(
                chat_id,
                "🎉 <b>Доступ одобрен!</b> У вас свой личный профиль: фильтры, города, избранное и отклики полностью изолированы.",
                parse_mode=ParseMode.HTML,
                reply_markup=views.main_reply_keyboard(),
            )
            text, kb = await self.ui.render_home(user_id=int(user["id"]))
            await self.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception as exc:
            log.warning("Не удалось уведомить пользователя %s об одобрении: %s", chat_id, exc)

    def spawn_manual_check(self, chat_id: int, user_id: int | None = None) -> None:
        task = asyncio.create_task(self._manual_check(chat_id, user_id), name="manual-check")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _manual_check(self, chat_id: int, user_id: int | None = None) -> None:
        uid = self.storage.admin_user_id if user_id is None else int(user_id)
        report = await self.engine.cycle(force=True, only_user_id=uid)
        if self.bot is None:
            return
        user_cfg = await self.storage.get_user_settings(uid, self.cfg)
        st_map = self.engine.status_for(uid)
        lines = ["✅ <b>Проверка завершена:</b>"]
        for p in PARSERS:
            sh = st_map[p.SOURCE]
            enabled = p.SOURCE in user_cfg.enabled_sources
            mark = "⏸" if not enabled else {"ok": "✅", "error": "❌"}.get(sh.state, "•")
            lines.append(f"{mark} <b>{html.escape(p.NAME)}</b>: {html.escape(sh.detail)}")
        if report.sent == 0 and report.errors == 0:
            lines.append("\nНовых подходящих вакансий сейчас нет.")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🎛 Панель", callback_data="ui:home"),
                    InlineKeyboardButton(text="🎯 Фильтры", callback_data="ui:filters"),
                ]
            ]
        )
        try:
            await self.bot.send_message(chat_id, "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception as exc:
            log.warning("Не удалось отправить итог проверки: %s", exc)

    async def cycle(self, force: bool = False) -> dict[str, int | bool]:
        if self.bot is None:
            raise RuntimeError("Бот не инициализирован (запустите run())")
        report = await self.engine.cycle(force=force)
        return report.to_dict()

    async def run(self, *, open_browser: bool = False) -> None:
        if not self.cfg.bot_token:
            raise SystemExit("BOT_TOKEN не задан: скопируйте .env.example в .env и заполните")

        self.bot = Bot(self.cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        await self.storage.apply_to_settings(self.cfg)
        # При автозапуске Windows сеть может подняться с задержкой — мягко ждём доступности Telegram API
        for attempt in range(1, 31):
            try:
                me = await self.bot.get_me()
                self.bot_username = me.username or ""
                break
            except Exception as exc:
                if attempt == 1:
                    log.warning("Ожидание сети при старте (Telegram API недоступен): %s", exc)
                if attempt >= 30:
                    log.warning("Не удалось получить username бота после %d попыток: %s", attempt, exc)
                    break
                await asyncio.sleep(3.0)
        try:
            await self.bot.set_my_commands(
                [
                    BotCommand(command="start", description="🎛 Открыть панель и кнопки управления"),
                ]
            )
        except Exception as exc:
            log.warning("Не удалось обновить меню команд Telegram: %s", exc)

        admin = await self.storage.get_admin_user()
        log.info(
            "Бот @%s | Админ TG ID: %s",
            self.bot_username or "?",
            (admin and admin["telegram_id"]) or self.cfg.chat_id or "не привязан (нужен /start)",
        )

        if self.cfg.web_enabled:
            self._web = WebDashboard(
                engine=self.engine,
                bot_username=self.bot_username,
                on_pending_user=self.notify_admin_pending_user,
                on_user_approved=self.notify_user_approved,
            )
            try:
                await self._web.start(self.cfg.web_host, self.cfg.web_port, open_browser=open_browser)
            except OSError as exc:
                log.warning("Не удалось запустить Web-дашборд на %s:%d: %s", self.cfg.web_host, self.cfg.web_port, exc)
                self._web = None

            if self._web is not None:
                public_url = self.cfg.web_public_url
                if not public_url and self.cfg.miniapp_tunnel in ("cloudflared", "auto", "1", "true"):
                    self._tunnel = CloudflareTunnel()
                    target = f"http://{self.cfg.web_host}:{self.cfg.web_port}"
                    started_url = await self._tunnel.start(target)
                    if started_url:
                        public_url = started_url
                        self.cfg.web_public_url = started_url

                if public_url.startswith("https://"):
                    await self.sync_miniapp_menu_button(public_url)

        poll_task = asyncio.create_task(self.engine.poll_forever(), name="vacancy-poll-loop")
        try:
            await self.dp.start_polling(self.bot)
        finally:
            poll_task.cancel()
            with suppress(asyncio.CancelledError):
                await poll_task
            for task in list(self._tasks):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if self._tunnel is not None:
                await self._tunnel.stop()
            if self._web is not None:
                await self._web.stop()
            await self.fetcher.close()
            await self.storage.close()
            log.info("Бот остановлен")

    async def sync_miniapp_menu_button(self, public_url: str | None = None, *, chat_id: int | None = None) -> None:
        """Устанавливает нативную кнопку Mini App рядом с полем ввода в Telegram."""
        url = (public_url or self.cfg.web_public_url or "").strip()
        if self.bot is None or not url.startswith("https://"):
            return
        btn = MenuButtonWebApp(text="📱 Дашборд", web_app=WebAppInfo(url=url))
        try:
            if chat_id is not None:
                await self.bot.set_chat_menu_button(chat_id=chat_id, menu_button=btn)
                return
            # Ставим кнопку глобально + всем активным пользователям
            await self.bot.set_chat_menu_button(menu_button=btn)
            for u in await self.storage.list_active_users():
                if u.get("telegram_id"):
                    with suppress(Exception):
                        await self.bot.set_chat_menu_button(chat_id=int(u["telegram_id"]), menu_button=btn)
            log.info("Telegram Mini App кнопка подключена: %s", url)
        except Exception as exc:
            log.warning("Не удалось установить кнопку Telegram Mini App: %s", exc)
