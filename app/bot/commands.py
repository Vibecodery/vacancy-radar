"""Точка входа /start с поддержкой мультиаккаунтов, инвайтов и 1-tap входа на сайт."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING

from aiogram import Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

if TYPE_CHECKING:  # pragma: no cover
    from app.bot.runner import VacancyBot


def _tg_display_name(message: Message) -> str:
    u = message.from_user
    if not u:
        return f"TG {message.chat.id}"
    full = " ".join(p for p in (u.first_name, u.last_name) if p).strip()
    if full:
        return full
    return f"@{u.username}" if u.username else f"TG {message.chat.id}"


def register_commands(router: Router, app: "VacancyBot") -> None:
    storage = app.storage
    engine = app.engine
    ui = app.ui

    @router.message(CommandStart())
    async def cmd_start(message: Message, command: CommandObject) -> None:
        chat_id = message.chat.id
        payload = (command.args or "").strip()
        disp = _tg_display_name(message)
        tg_un = f"@{message.from_user.username}" if (message.from_user and message.from_user.username) else ""

        # Привязываем первого владельца к админу, если CHAT_ID ещё не был задан
        admin = await storage.get_admin_user()
        if admin and admin["telegram_id"] is None and engine.cfg.chat_id == 0:
            await storage.update_user_meta(int(admin["id"]), telegram_id=chat_id, display_name=disp)
            engine.cfg.chat_id = chat_id

        user = await storage.get_user_by_telegram(chat_id)

        # 1. Диплинк входа в Web-браузер: /start login_<CODE>
        if payload.startswith("login_"):
            code = payload[6:].strip()
            tok = await storage.get_tg_login_token(code)
            if not tok or tok["status"] != "pending":
                await message.answer(
                    "⚠️ Ссылка для входа устарела или уже использована. Нажмите «✈️ Войти через Telegram» на сайте ещё раз."
                )
                return

            if user is None:
                user = await storage.create_user(telegram_id=chat_id, display_name=disp, role="user", status="pending")
                await app.notify_admin_pending_user(user, extra_info=f"{tg_un} (вход с сайта)".strip())
                await message.answer(
                    "⏳ <b>Вы ещё не зарегистрированы.</b>\n"
                    "Заявка на доступ отправлена администратору — после одобрения нажмите «✈️ Войти через Telegram» ещё раз.\n"
                    "<i>Если у вас есть инвайт-код, отправьте его прямо сюда.</i>",
                    parse_mode=ParseMode.HTML,
                )
                return

            if user["status"] == "banned":
                await message.answer("⛔ Доступ к вашему аккаунту ограничен администратором.")
                return
            if user["status"] != "active":
                await message.answer(
                    "⏳ Ваша заявка ещё на рассмотрении у администратора.\n"
                    "Если у вас есть инвайт-код — отправьте его сюда текстом."
                )
                return

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="✅ Подтвердить вход", callback_data=f"auth:ok:{code}"),
                        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"auth:no:{code}"),
                    ]
                ]
            )
            await message.answer(
                "🔐 <b>Подтверждение входа в Web-дашборд</b>\n\n"
                f"Аккаунт: <b>{html.escape(user['display_name'])}</b>\n"
                "Подтверждаете вход с браузера?",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return

        # 2. Диплинк регистрации по инвайту: /start inv_<CODE>
        if payload.startswith("inv_"):
            inv_code = payload[4:].strip().upper()
            if user and user["status"] == "active":
                await app.sync_miniapp_menu_button(chat_id=chat_id)
                await ui.send_home(message, user_id=int(user["id"]), attach_dock=True)
                return
            if user and user["status"] == "banned":
                await message.answer("⛔ Доступ к вашему аккаунту ограничен администратором.")
                return
            if await storage.consume_invite(inv_code):
                if user is None:
                    user = await storage.create_user(
                        telegram_id=chat_id, display_name=disp, role="user", status="active"
                    )
                else:
                    user = await storage.update_user_meta(int(user["id"]), status="active", display_name=disp)
                await app.sync_miniapp_menu_button(chat_id=chat_id)
                await message.answer("🎉 <b>Инвайт принят!</b> Ваш личный профиль создан.", parse_mode=ParseMode.HTML)
                await ui.send_home(message, user_id=int(user["id"]), attach_dock=True)
                return
            await message.answer("❌ Инвайт-код недействителен или уже использован.")
            return

        # 3. Обычный /start
        if user is None:
            user = await storage.create_user(telegram_id=chat_id, display_name=disp, role="user", status="pending")
            await app.notify_admin_pending_user(user, extra_info=tg_un)
            await message.answer(
                "👋 <b>Заявка на доступ отправлена администратору.</b>\n\n"
                "Как только он нажмёт «Одобрить», бот пришлёт уведомление и откроет ваш личный кабинет.\n"
                "<i>Если у вас есть инвайт-код — просто отправьте его сюда сообщением.</i>",
                parse_mode=ParseMode.HTML,
            )
            return

        if user["status"] == "banned":
            await message.answer("⛔ Доступ к вашему аккаунту ограничен администратором.")
            return
        if user["status"] != "active":
            await message.answer(
                "⏳ Ваша заявка ещё на рассмотрении у администратора.\n"
                "Если у вас есть инвайт-код — отправьте его прямо сюда текстом."
            )
            return

        await app.sync_miniapp_menu_button(chat_id=chat_id)
        await ui.send_home(message, user_id=int(user["id"]), attach_dock=True)

    @router.message(Command("menu", "help"))
    async def cmd_menu(message: Message) -> None:
        user = await app.get_active_tg_user(message.chat.id)
        if not user:
            await message.answer("Нажмите /start для входа или запроса доступа.")
            return
        await ui.send_home(message, user_id=int(user["id"]), attach_dock=True)
