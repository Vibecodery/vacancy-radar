"""Мультипользовательский обработчик кнопок Telegram, визардов, админки и 1-tap входа."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message

from app.bot import views
from app.bot.notifier import (
    STAGE_LABELS,
    STAGE_SHORT,
    format_message,
    queue_action_markup,
    send_vacancy,
    vacancy_markup,
)
from app.config import Settings, normalize_hhmm
from app.core.filters import allowed, canon_city
from app.core.models import Vacancy, normalize_company

if TYPE_CHECKING:  # pragma: no cover
    from app.bot.runner import VacancyBot

log = logging.getLogger("vacancy.ui")

STAGE_CYCLE: tuple[str, ...] = ("", "applied", "interview", "offer", "rejected")
INPUT_TTL_SEC = 300.0
INVITE_TEXT_RE = re.compile(r"^[A-Z0-9]{6,12}$", re.IGNORECASE)


def split_csv_args(raw: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,;]+", raw) if part.strip()]


async def safe_edit(
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    try:
        await message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).casefold():
            log.warning("Не удалось обновить сообщение UI: %s", exc)


class TelegramUI:
    """Контроллер интерактивных меню и callback-кнопок Telegram для каждого пользователя."""

    def __init__(self, app: "VacancyBot") -> None:
        self.app = app
        # chat_id -> (mode, extra, expires_at_monotonic)
        self._pending_input: dict[int, tuple[str, str | None, float]] = {}
        # chat_id -> последний поисковый запрос по базе
        self._last_search: dict[int, str] = {}
        # user_id -> защита от повторных кликов «Показать 10 / Показать все» и флаг остановки
        self._queue_sending: set[int] = set()
        self._queue_cancel: dict[int, asyncio.Event] = {}

    @property
    def engine(self):
        return self.app.engine

    @property
    def storage(self):
        return self.app.storage

    # Делегирующие методы (совместимы с тестами: user_id/cfg опциональны)
    async def render_home(self, user_id: int | None = None):
        return await views.render_home(self.engine, user_id=user_id)

    def render_filters(self, cfg: Settings | None = None):
        return views.render_filters(self.engine, cfg=cfg)

    def render_employment(self, cfg: Settings | None = None):
        return views.render_employment(self.engine, cfg=cfg)

    def render_template(self, cfg: Settings | None = None):
        return views.render_template(self.engine, cfg=cfg)

    def render_quiet(self, cfg: Settings | None = None):
        return views.render_quiet(self.engine, cfg=cfg)

    def render_sources(self, cfg: Settings | None = None, user_id: int | None = None):
        return views.render_sources(self.engine, cfg=cfg, user_id=user_id)

    def render_cities(self, cfg: Settings | None = None):
        return views.render_cities(self.engine, cfg=cfg)

    def render_salary(self, cfg: Settings | None = None):
        return views.render_salary(self.engine, cfg=cfg)

    def render_words(self, kind: str, cfg: Settings | None = None):
        return views.render_words(self.engine, kind, cfg=cfg)

    async def render_saved(self, page: int = 0, user_id: int | None = None):
        return await views.render_saved(self.engine, page, user_id=user_id)

    async def render_search(self, query: str, page: int = 0, user_id: int | None = None):
        return await views.render_search(self.engine, query, page, user_id=user_id)

    async def render_crm(self, page: int = 0, user_id: int | None = None):
        return await views.render_crm(self.engine, page, user_id=user_id)

    async def render_blacklist(self, user_id: int | None = None):
        return await views.render_blacklist(self.engine, user_id=user_id)

    async def render_stats(self, user_id: int | None = None):
        return await views.render_stats(self.engine, user_id=user_id)

    async def render_admin(self):
        return await views.render_admin(self.engine, bot_username=self.app.bot_username)

    async def send_home(
        self,
        message: Message,
        *,
        user_id: int | None = None,
        attach_dock: bool = False,
    ) -> None:
        self._pending_input.pop(message.chat.id, None)
        if attach_dock:
            await message.answer(
                "👋 <b>Vacancy Radar готов к работе.</b> Всё управление — кнопками ниже.",
                parse_mode=ParseMode.HTML,
                reply_markup=views.main_reply_keyboard(),
            )
        text, kb = await self.render_home(user_id=user_id)
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    async def _user_cfg(self, user: dict[str, Any]) -> Settings:
        return self.storage.build_user_settings(user, self.engine.cfg)

    async def _resolve_active_cb(self, cb: CallbackQuery) -> dict[str, Any] | None:
        if cb.message is None:
            return None
        return await self.app.get_active_tg_user(cb.message.chat.id)

    def _set_wizard(self, chat_id: int, mode: str, extra: str | None = None) -> None:
        self._pending_input[chat_id] = (mode, extra, time.monotonic() + INPUT_TTL_SEC)

    async def _save_settings(self, user_id: int, updates: dict) -> Settings:
        await self.storage.update_and_save_settings(updates, self.engine.cfg, user_id=user_id)
        self.engine.events.emit("state_changed", updates, user_id=user_id)
        return await self.storage.get_user_settings(user_id, self.engine.cfg)

    async def _handle_dock_button(self, message: Message, label: str, user: dict[str, Any]) -> bool:
        chat_id = message.chat.id
        uid = int(user["id"])
        u_cfg = await self._user_cfg(user)

        if label == views.BTN_HOME:
            await self.send_home(message, user_id=uid)
            return True
        if label == views.BTN_SEARCH:
            self._set_wizard(chat_id, "db_search", None)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="✖ Отмена", callback_data="ui:cancel_input")]]
            )
            await message.answer(
                "🔍 <b>Поиск по вашей базе</b>\n\n"
                "Отправьте ключевое слово, профессию или компанию:\n"
                "<i>Например: продавец, водитель, грузчик, Аврора, бронювання</i>\n"
                "RU/UK синонимы и регистр учитываются автоматически.",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return True
        if label == views.BTN_CHECK:
            self._pending_input.pop(chat_id, None)
            if self.engine.is_checking:
                await message.answer("⏳ Проверка уже выполняется, подождите завершения…")
            else:
                await message.answer("🔄 Запускаю проверку по всем вашим активным сайтам…")
                self.app.spawn_manual_check(chat_id, user_id=uid)
            return True

        screen_text: str | None = None
        screen_kb: InlineKeyboardMarkup | None = None
        if label == views.BTN_FILTERS:
            screen_text, screen_kb = self.render_filters(u_cfg)
        elif label == views.BTN_CITIES:
            screen_text, screen_kb = self.render_cities(u_cfg)
        elif label == views.BTN_SALARY:
            screen_text, screen_kb = self.render_salary(u_cfg)
        elif label == views.BTN_SAVED:
            screen_text, screen_kb = await self.render_saved(0, user_id=uid)
        elif label == views.BTN_CRM:
            screen_text, screen_kb = await self.render_crm(0, user_id=uid)
        elif label == views.BTN_STATS:
            screen_text, screen_kb = await self.render_stats(user_id=uid)

        if screen_text is not None:
            self._pending_input.pop(chat_id, None)
            await message.answer(
                screen_text,
                parse_mode=ParseMode.HTML,
                reply_markup=screen_kb,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            return True
        return False

    def register(self, router: Router) -> None:
        @router.callback_query(F.data.startswith("auth:"))
        async def on_auth_confirm(cb: CallbackQuery) -> None:
            user = await self._resolve_active_cb(cb)
            if not user:
                await cb.answer("Нет активного доступа", show_alert=True)
                return
            await self._handle_auth_cb(cb, user)

        @router.callback_query(F.data.startswith("adm:"))
        async def on_admin_action(cb: CallbackQuery) -> None:
            user = await self._resolve_active_cb(cb)
            if not user or user["role"] != "admin":
                await cb.answer("Доступ только для администратора", show_alert=True)
                return
            await self._handle_admin_cb(cb, user)

        @router.callback_query(F.data.startswith("ui:"))
        async def on_ui(cb: CallbackQuery) -> None:
            user = await self._resolve_active_cb(cb)
            if not user:
                await cb.answer("Доступ не одобрен. Нажмите /start.", show_alert=True)
                return
            await self._handle_ui(cb, user)

        @router.callback_query(F.data.startswith("v:"))
        async def on_vacancy_action(cb: CallbackQuery) -> None:
            user = await self._resolve_active_cb(cb)
            if not user:
                await cb.answer("Доступ не одобрен", show_alert=True)
                return
            await self._handle_vacancy_action(cb, user)

        @router.callback_query(F.data.startswith("q:"))
        async def on_queue_action(cb: CallbackQuery) -> None:
            user = await self._resolve_active_cb(cb)
            if not user:
                await cb.answer("Доступ не одобрен", show_alert=True)
                return
            await self._handle_queue_action(cb, user)

        @router.message(F.text & ~F.text.startswith("/"))
        async def on_text_input(message: Message) -> None:
            txt = (message.text or "").strip()
            if not txt:
                return
            user = await self.storage.get_user_by_telegram(message.chat.id)

            # Если пользователь ещё в ожидании и прислал инвайт-код текстом — активируем сразу!
            if user is None or user["status"] == "pending":
                if INVITE_TEXT_RE.match(txt) and await self.storage.consume_invite(txt):
                    if user is None:
                        u = message.from_user
                        disp = " ".join(p for p in ((u.first_name if u else ""), (u.last_name if u else "")) if p).strip() or f"TG {message.chat.id}"
                        user = await self.storage.create_user(
                            telegram_id=message.chat.id, display_name=disp, role="user", status="active"
                        )
                    else:
                        user = await self.storage.update_user_meta(int(user["id"]), status="active")
                    await self.app.sync_miniapp_menu_button(chat_id=message.chat.id)
                    await message.answer("🎉 <b>Инвайт принят!</b> Доступ открыт.", parse_mode=ParseMode.HTML)
                    await self.send_home(message, user_id=int(user["id"]), attach_dock=True)
                    return
                return

            if user["status"] != "active":
                return

            if await self._handle_dock_button(message, txt, user):
                return
            entry = self._pending_input.pop(message.chat.id, None)
            if not entry:
                return
            mode, extra, expires_at = entry
            if time.monotonic() > expires_at:
                return
            await self._process_text_input(message, user, mode, extra)

    async def _handle_auth_cb(self, cb: CallbackQuery, user: dict[str, Any]) -> None:
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3 or cb.message is None:
            return
        decision, code = parts[1], parts[2]
        approved = decision == "ok"
        ok = await self.storage.resolve_tg_login_token(code, int(user["id"]), approved=approved)
        if not ok:
            await safe_edit(cb.message, "⚠️ Ссылка для входа уже устарела или использована.")
            await cb.answer("Устарело")
            return
        if approved:
            await safe_edit(
                cb.message,
                f"✅ <b>Вход в браузере подтверждён!</b>\nВы вошли как <b>{html.escape(user['display_name'])}</b> — можно вернуться во вкладку браузера.",
            )
            await cb.answer("Вход подтверждён")
        else:
            await safe_edit(cb.message, "❌ Запрос на вход в браузере отклонён.")
            await cb.answer("Отклонено")

    async def _handle_admin_cb(self, cb: CallbackQuery, admin: dict[str, Any]) -> None:
        parts = (cb.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        msg = cb.message
        if msg is None:
            return

        if action == "newinv":
            inv = await self.storage.create_invite(created_by=int(admin["id"]), max_uses=1)
            code = inv["code"]
            link = f"https://t.me/{self.app.bot_username}?start=inv_{code}" if self.app.bot_username else ""
            text, kb = await self.render_admin()
            await safe_edit(msg, text, kb)
            note = f"🎟 <b>Новый одноразовый инвайт создан:</b>\n\nКод для сайта/бота: <code>{code}</code>"
            if link:
                note += f"\nСсылка в Telegram: {link}"
            await msg.answer(note, parse_mode=ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True))
            await cb.answer(f"Инвайт {code} создан")
            return

        target_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if not target_id or target_id == int(admin["id"]):
            await cb.answer("Нельзя изменить свой аккаунт админа", show_alert=True)
            return

        target = await self.storage.get_user(target_id)
        if not target:
            await cb.answer("Пользователь не найден", show_alert=True)
            return

        if action == "approve":
            updated = await self.storage.update_user_meta(target_id, status="active")
            if updated:
                await self.app.notify_user_approved(updated)
            self.engine.events.emit("state_changed", {"admin_users": True}, user_id=int(admin["id"]))
            await cb.answer(f"✅ {target['display_name']} одобрен")
        elif action == "reject":
            await self.storage.delete_user(target_id)
            if self.app.bot and target.get("telegram_id"):
                try:
                    await self.app.bot.send_message(int(target["telegram_id"]), "❌ Администратор отклонил заявку на доступ.")
                except Exception:
                    pass
            await cb.answer("Заявка отклонена")
        elif action == "ban":
            await self.storage.update_user_meta(target_id, status="banned")
            await cb.answer(f"🚫 {target['display_name']} заблокирован")
        elif action == "unban":
            await self.storage.update_user_meta(target_id, status="active")
            await cb.answer(f"♻️ {target['display_name']} разблокирован")
        elif action == "del":
            await self.storage.delete_user(target_id)
            await cb.answer("Пользователь удалён")

        text, kb = await self.render_admin()
        await safe_edit(msg, text, kb)

    async def _handle_ui(self, cb: CallbackQuery, user: dict[str, Any]) -> None:
        data = cb.data or ""
        msg = cb.message
        if msg is None:
            return
        chat_id = msg.chat.id
        uid = int(user["id"])
        cfg = await self._user_cfg(user)
        self._pending_input.pop(chat_id, None)

        if data == "ui:home":
            text, kb = await self.render_home(user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data == "ui:admin":
            if user["role"] != "admin":
                await cb.answer("Доступ только для администратора", show_alert=True)
                return
            text, kb = await self.render_admin()
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data == "ui:delmsg":
            try:
                await msg.delete()
            except TelegramBadRequest:
                pass
            await cb.answer()
            return

        if data == "ui:toggle_pause":
            new_paused = await self.engine.set_user_paused(uid, not bool(user["paused"]))
            text, kb = await self.render_home(user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer("⏸ Поставлено на паузу" if new_paused else "▶️ Рассылка активна")
            return

        if data == "ui:check":
            if self.engine.is_checking:
                await cb.answer("⏳ Проверка уже выполняется...", show_alert=True)
                return
            await cb.answer("🔄 Запускаю проверку по вашим источникам...")
            self.app.spawn_manual_check(chat_id, user_id=uid)
            return

        if data == "ui:stats":
            text, kb = await self.render_stats(user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data == "ui:filters":
            text, kb = self.render_filters(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data == "ui:quiet":
            text, kb = self.render_quiet(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data == "ui:qt:toggle":
            cfg = await self._save_settings(uid, {"quiet_enabled": not cfg.quiet_enabled})
            text, kb = self.render_quiet(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer("🌙 Тихие часы включены" if cfg.quiet_enabled else "Тихие часы выключены")
            return

        if data.startswith("ui:qt:set:"):
            span = data.split(":", 3)[3]
            if "-" in span:
                s_t, e_t = span.split("-", 1)
                cfg = await self._save_settings(uid, {"quiet_enabled": True, "quiet_start": s_t, "quiet_end": e_t})
            text, kb = self.render_quiet(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer(f"Тихие часы: {cfg.quiet_start}–{cfg.quiet_end}")
            return

        if data.startswith("ui:f:"):
            flag_map = {
                "nocv": ("no_cv", not cfg.no_cv),
                "noexp": ("no_experience", not cfg.no_experience),
                "disab": ("disability", not cfg.disability),
                "stud": ("students", not cfg.students),
                "resv": ("reservation", not cfg.reservation),
                "noag": ("no_agencies", not cfg.no_agencies),
                "nomil": ("no_military", not cfg.no_military),
                "nomed": ("no_medical", not cfg.no_medical),
                "phone": ("has_phone", not cfg.has_phone),
                "cross": ("cross_source_dedup", not cfg.cross_source_dedup),
                "allkw": ("require_all_keywords", not cfg.require_all_keywords),
                "strict": ("strict_salary", not cfg.strict_salary),
            }
            tag = data.split(":", 2)[2]
            if tag in flag_map:
                field_name, new_val = flag_map[tag]
                cfg = await self._save_settings(uid, {field_name: new_val})
            text, kb = self.render_filters(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer("Сохранено")
            return

        if data == "ui:employment":
            text, kb = self.render_employment(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:emp:"):
            val = data.split(":", 2)[2]
            if val == "__clear__":
                new_emp: list[str] = []
            else:
                norm_v = val.casefold().replace("ё", "е")
                cur = list(cfg.employment)
                matched = [e for e in cur if e.casefold().replace("ё", "е") == norm_v]
                new_emp = [e for e in cur if e not in matched] if matched else [*cur, val]
            cfg = await self._save_settings(uid, {"employment": new_emp})
            text, kb = self.render_employment(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer("Занятость обновлена")
            return

        if data == "ui:template":
            text, kb = self.render_template(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data == "ui:sources":
            text, kb = self.render_sources(cfg, user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:src:"):
            src = data.split(":", 2)[2]
            cur = list(cfg.enabled_sources)
            if src in cur:
                if len(cur) <= 1:
                    await cb.answer("Должен остаться хотя бы 1 источник", show_alert=True)
                    return
                cur.remove(src)
            else:
                cur.append(src)
            cfg = await self._save_settings(uid, {"enabled_sources": cur})
            text, kb = self.render_sources(cfg, user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer("Источники обновлены")
            return

        if data == "ui:cities":
            text, kb = self.render_cities(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:ct:"):
            val = data.split(":", 2)[2]
            if val == "__clear__":
                new_cities: list[str] = []
            else:
                cur = list(cfg.cities)
                target_canon = canon_city(val)
                matched = [c for c in cur if c.casefold() == val.casefold() or canon_city(c) == target_canon]
                new_cities = [c for c in cur if c not in matched] if matched else [*cur, val]
            cfg = await self._save_settings(uid, {"cities": new_cities})
            text, kb = self.render_cities(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer("Города обновлены")
            return

        if data == "ui:salary":
            text, kb = self.render_salary(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:sal:"):
            try:
                val = float(data.split(":", 2)[2])
            except ValueError:
                val = 0.0
            cfg = await self._save_settings(uid, {"salary_min": val})
            text, kb = self.render_salary(cfg)
            await safe_edit(msg, text, kb)
            await cb.answer(f"Зарплата: {views.fmt_salary_min(cfg.salary_min)}")
            return

        if data in ("ui:keywords", "ui:exclude"):
            text, kb = self.render_words(data.split(":", 1)[1], cfg)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:clr:"):
            kind = data.split(":", 2)[2]
            field_name = "keywords" if kind == "kw" else "exclude"
            cfg = await self._save_settings(uid, {field_name: []})
            text, kb = self.render_words(field_name, cfg)
            await safe_edit(msg, text, kb)
            await cb.answer("Список очищен")
            return

        if data.startswith("ui:saved:"):
            page = int(data.split(":", 2)[2] or 0)
            text, kb = await self.render_saved(page, user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:srch:"):
            page = int(data.split(":", 2)[2] or 0)
            query = self._last_search.get(chat_id, "")
            text, kb = await self.render_search(query, page, user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:srchsend:"):
            page = int(data.split(":", 2)[2] or 0)
            query = self._last_search.get(chat_id, "")
            if not query or self.app.bot is None:
                await cb.answer("Сначала выполните поиск", show_alert=True)
                return
            items, _ = await self.storage.list_vacancies(
                tab="all", q=query, limit=views.SEARCH_PER_PAGE, offset=page * views.SEARCH_PER_PAGE, user_id=uid
            )
            if not items:
                await cb.answer("На этой странице нет вакансий", show_alert=True)
                return
            await cb.answer(f"📬 Отправляю {len(items)} карточек...")
            for item in items:
                vkey = item["key"]
                vac = Vacancy(
                    source=item["source"],
                    id=vkey.split(":", 1)[1] if ":" in vkey else vkey,
                    title=item["title"],
                    url=item["url"],
                    company=item["company"],
                    city=item["city"],
                    salary=item["salary"],
                    employment=item["employment"],
                    published=item["published"],
                    description=item["description"],
                    remote=item["remote"],
                )
                if not await send_vacancy(self.app.bot, chat_id, vac):
                    break
                if cfg.tg_pause > 0:
                    await asyncio.sleep(min(cfg.tg_pause, 0.8))
            return

        if data.startswith("ui:rmsav:"):
            parts = data.split(":", 3)
            page = int(parts[2] or 0)
            await self.storage.toggle_saved(parts[3], user_id=uid)
            self.engine.events.emit("vacancy_updated", {"key": parts[3]}, user_id=uid)
            text, kb = await self.render_saved(page, user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer("Убрано из избранного")
            return

        if data.startswith("ui:crm:"):
            page = int(data.split(":", 2)[2] or 0)
            text, kb = await self.render_crm(page, user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:cs:"):
            parts = data.split(":", 4)
            if len(parts) == 5:
                page = int(parts[2] or 0)
                new_stage = "" if parts[3] == "none" else parts[3]
                vkey = parts[4]
                await self.storage.update_crm(vkey, stage=new_stage, user_id=uid)
                self.engine.events.emit("vacancy_updated", {"key": vkey}, user_id=uid)
                text, kb = await self.render_crm(page, user_id=uid)
                await safe_edit(msg, text, kb)
                await cb.answer(STAGE_SHORT.get(new_stage, "Убрано из откликов"))
            return

        if data.startswith("ui:cnote:"):
            vkey = data.split(":", 2)[2]
            row = await self.storage.get_vacancy(vkey, user_id=uid)
            cur_note = f"\nТекущая заметка: <i>{html.escape(row['note'])}</i>" if (row and row["note"]) else ""
            title = html.escape(row["title"]) if row else vkey
            self._set_wizard(chat_id, "crm_note", vkey)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="✖ Отмена", callback_data="ui:cancel_input")]]
            )
            await safe_edit(
                msg,
                f"📝 Отправьте заметку для <b>{title}</b>\n(отправьте <code>-</code> чтобы очистить):{cur_note}",
                kb,
            )
            await cb.answer("Жду текст заметки (5 мин)")
            return

        if data == "ui:blacklist":
            text, kb = await self.render_blacklist(user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer()
            return

        if data.startswith("ui:unblk:"):
            raw_id = data.split(":", 2)[2]
            if raw_id.isdigit():
                await self.storage.unblock_company_by_id(int(raw_id), user_id=uid)
            else:
                await self.storage.unblock_company(raw_id, user_id=uid)
            self.engine.events.emit("state_changed", {"blacklist": True}, user_id=uid)
            text, kb = await self.render_blacklist(user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer("Компания разблокирована")
            return

        if data.startswith("ui:ask:"):
            mode = data.split(":", 2)[2]
            prompts = {
                "kw_add": "🔑 Отправьте ключевые слова для <b>добавления</b> (через запятую):\n<i>Например: django, fastapi, ai</i>",
                "kw_set": "🔑 Отправьте новый список <b>ключевых слов</b> (через запятую):\n<i>Например: python, backend, разработчик</i>",
                "ex_add": "🚫 Отправьте слова для <b>добавления в исключения</b> (через запятую):",
                "ex_set": "🚫 Отправьте новый список <b>исключений</b> (через запятую):",
                "city_set": "🏙 Отправьте список <b>городов</b> (через запятую):\n<i>Например: Киев, Сумы, Кривой Рог, удалённо</i>",
                "sal_set": "💰 Отправьте минимальную <b>зарплату в грн</b> (число, 0 — отключить):\n<i>Например: 45000</i>",
                "blk_add": "⛔ Отправьте название <b>компании</b> для добавления в чёрный список:",
                "quiet_set": "🌙 Отправьте интервал тихих часов в формате <code>ЧЧ:ММ-ЧЧ:ММ</code>:\n<i>Например: 22:30-08:30</i>",
                "tpl_set": "✍️ Отправьте текст <b>шаблона отклика</b> (можно использовать <code>{title}</code> и <code>{company}</code>):",
                "db_search": (
                    "🔍 <b>Поиск по вашей базе</b>\n\n"
                    "Отправьте ключевое слово, профессию или компанию:\n"
                    "<i>Например: продавец, водитель, грузчик, Аврора, бронювання</i>\n"
                    "RU/UK синонимы и регистр учитываются автоматически."
                ),
            }
            self._set_wizard(chat_id, mode, None)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="✖ Отмена", callback_data="ui:cancel_input")]]
            )
            await safe_edit(msg, prompts.get(mode, "Отправьте новое значение:"), kb)
            await cb.answer("Жду сообщение в чате (5 мин)")
            return

        if data == "ui:cancel_input":
            self._pending_input.pop(chat_id, None)
            text, kb = await self.render_home(user_id=uid)
            await safe_edit(msg, text, kb)
            await cb.answer("Отменено")
            return

    async def _process_text_input(
        self, message: Message, user: dict[str, Any], mode: str, extra: str | None = None
    ) -> None:
        raw = (message.text or "").strip()
        if not raw:
            return
        uid = int(user["id"])
        cfg = await self._user_cfg(user)

        if mode == "kw_add":
            cfg = await self._save_settings(uid, {"keywords": list(dict.fromkeys(cfg.keywords + split_csv_args(raw)))})
            text, kb = self.render_words("keywords", cfg)
        elif mode == "kw_set":
            cfg = await self._save_settings(uid, {"keywords": split_csv_args(raw)})
            text, kb = self.render_words("keywords", cfg)
        elif mode == "ex_add":
            cfg = await self._save_settings(uid, {"exclude": list(dict.fromkeys(cfg.exclude + split_csv_args(raw)))})
            text, kb = self.render_words("exclude", cfg)
        elif mode == "ex_set":
            cfg = await self._save_settings(uid, {"exclude": split_csv_args(raw)})
            text, kb = self.render_words("exclude", cfg)
        elif mode == "city_set":
            cfg = await self._save_settings(uid, {"cities": split_csv_args(raw)})
            text, kb = self.render_cities(cfg)
        elif mode == "sal_set":
            cleaned = re.sub(r"[\s\u00a0]+", "", raw).replace(",", ".")
            try:
                val = float(cleaned)
            except ValueError:
                self._set_wizard(message.chat.id, mode, extra)
                await message.answer(
                    "⚠️ Введите число в грн, например <code>40000</code> (попробуйте ещё раз).",
                    parse_mode=ParseMode.HTML,
                )
                return
            cfg = await self._save_settings(uid, {"salary_min": val})
            text, kb = self.render_salary(cfg)
        elif mode == "blk_add":
            await self.storage.block_company(raw, user_id=uid)
            self.engine.events.emit("state_changed", {"blacklist": True}, user_id=uid)
            text, kb = await self.render_blacklist(user_id=uid)
        elif mode == "quiet_set":
            m = re.match(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*[-–—\s]\s*([01]?\d|2[0-3]):([0-5]\d)\s*$", raw)
            if not m:
                self._set_wizard(message.chat.id, mode, extra)
                await message.answer(
                    "⚠️ Неверный формат. Пример: <code>23:00-08:00</code> (попробуйте ещё раз).",
                    parse_mode=ParseMode.HTML,
                )
                return
            s_t = normalize_hhmm(f"{m.group(1)}:{m.group(2)}", "23:00")
            e_t = normalize_hhmm(f"{m.group(3)}:{m.group(4)}", "08:00")
            cfg = await self._save_settings(uid, {"quiet_enabled": True, "quiet_start": s_t, "quiet_end": e_t})
            text, kb = self.render_quiet(cfg)
        elif mode == "crm_note" and extra:
            note_val = "" if raw in ("-", "очистить", "clear") else raw
            await self.storage.update_crm(extra, note=note_val, user_id=uid)
            self.engine.events.emit("vacancy_updated", {"key": extra}, user_id=uid)
            text, kb = await self.render_crm(0, user_id=uid)
        elif mode == "tpl_set":
            cfg = await self._save_settings(uid, {"reply_template": raw})
            text, kb = self.render_template(cfg)
        elif mode == "db_search":
            self._last_search[message.chat.id] = raw
            text, kb = await self.render_search(raw, 0, user_id=uid)
        else:
            text, kb = await self.render_home(user_id=uid)

        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    async def _handle_vacancy_action(self, cb: CallbackQuery, user: dict[str, Any]) -> None:
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3 or cb.message is None:
            return
        uid = int(user["id"])
        cfg = await self._user_cfg(user)
        action, key = parts[1], parts[2]
        row = await self.storage.get_vacancy(key, user_id=uid)
        if not row:
            await cb.answer("Вакансия не найдена в базе", show_alert=True)
            return

        vac = Vacancy(
            source=row["source"],
            id=key.split(":", 1)[1] if ":" in key else key,
            title=row["title"],
            url=row["url"],
            company=row["company"],
            city=row["city"],
            salary=row["salary"],
            employment=row["employment"],
            published=row["published"],
            description=row["description"],
            remote=row["remote"],
        )
        blocked = await self.storage.get_blocked_company_norms(uid)
        co_blk = bool(vac.company and normalize_company(vac.company) in blocked)

        if action == "tpl":
            tpl = (
                cfg.reply_template
                or "Здравствуйте! Интересует вакансия «{title}». Готов обсудить детали и приступить к работе."
            )
            ready = tpl.replace("{title}", vac.title or "вакансия").replace("{company}", vac.company or "")
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="✏️ Изменить шаблон", callback_data="ui:template"),
                        InlineKeyboardButton(text="✖ Закрыть", callback_data="ui:delmsg"),
                    ]
                ]
            )
            await cb.message.answer(
                "✍️ <b>Нажмите на текст ниже, чтобы скопировать и вставить в чат работодателю:</b>\n\n"
                f"<code>{html.escape(ready)}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            await cb.answer("Готово — нажмите на текст, чтобы скопировать")
            return

        if action == "save":
            saved = await self.storage.toggle_saved(key, user_id=uid)
            self.engine.events.emit("vacancy_updated", {"key": key, "saved": saved}, user_id=uid)
            try:
                await cb.message.edit_reply_markup(
                    reply_markup=vacancy_markup(vac, saved=bool(saved), company_blocked=co_blk, stage=row["stage"])
                )
            except TelegramBadRequest:
                pass
            await cb.answer("⭐ Добавлено в избранное" if saved else "Убрано из избранного")
            return

        if action == "apply":
            cur_stage = row["stage"] if row["stage"] in STAGE_CYCLE else ""
            next_stage = STAGE_CYCLE[(STAGE_CYCLE.index(cur_stage) + 1) % len(STAGE_CYCLE)]
            await self.storage.update_crm(key, stage=next_stage, user_id=uid)
            self.engine.events.emit("vacancy_updated", {"key": key, "stage": next_stage}, user_id=uid)
            try:
                await cb.message.edit_reply_markup(
                    reply_markup=vacancy_markup(vac, saved=row["saved"], company_blocked=co_blk, stage=next_stage)
                )
            except TelegramBadRequest:
                pass
            await cb.answer(STAGE_LABELS.get(next_stage, "Статус сброшен"))
            return

        if action == "blk":
            if not vac.company:
                await cb.answer("У этой вакансии не указана компания", show_alert=True)
                return
            await self.storage.block_company(vac.company, user_id=uid)
            self.engine.events.emit("state_changed", {"blacklist": True}, user_id=uid)
            try:
                await cb.message.edit_reply_markup(
                    reply_markup=vacancy_markup(vac, saved=row["saved"], company_blocked=True, stage=row["stage"])
                )
            except TelegramBadRequest:
                pass
            await cb.answer(f"🚫 {vac.company} добавлена в ваш чёрный список")
            return

        if action == "unblk":
            if vac.company:
                await self.storage.unblock_company(vac.company, user_id=uid)
                self.engine.events.emit("state_changed", {"blacklist": True}, user_id=uid)
            try:
                await cb.message.edit_reply_markup(
                    reply_markup=vacancy_markup(vac, saved=row["saved"], company_blocked=False, stage=row["stage"])
                )
            except TelegramBadRequest:
                pass
            await cb.answer(f"♻️ {vac.company} разблокирована")
            return

        if action == "hide":
            await self.storage.set_hidden(key, True, user_id=uid)
            self.engine.events.emit("vacancy_updated", {"key": key}, user_id=uid)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="↩️ Вернуть карточку", callback_data=f"v:restore:{key}")]]
            )
            await safe_edit(cb.message, f"<i>✖ Скрыто: {html.escape(vac.title)}</i>", kb)
            await cb.answer("Вакансия скрыта")
            return

        if action == "restore":
            await self.storage.set_hidden(key, False, user_id=uid)
            self.engine.events.emit("vacancy_updated", {"key": key}, user_id=uid)
            await safe_edit(
                cb.message,
                format_message(vac),
                vacancy_markup(vac, saved=row["saved"], company_blocked=co_blk, stage=row["stage"]),
            )
            await cb.answer("Карточка восстановлена")
            return

    async def _handle_queue_action(self, cb: CallbackQuery, user: dict[str, Any]) -> None:
        data = cb.data or ""
        if cb.message is None or self.app.bot is None:
            return
        chat_id = cb.message.chat.id
        uid = int(user["id"])
        cfg = await self._user_cfg(user)

        if data == "q:stop":
            ev = self._queue_cancel.get(uid)
            if ev is not None:
                ev.set()
                await cb.answer("⏹ Останавливаю отправку...")
            else:
                await safe_edit(cb.message, "⏹ Отправка уже завершена.")
                await cb.answer("Отправка не активна")
            return

        if data == "q:clear":
            ev = self._queue_cancel.get(uid)
            if ev is not None:
                ev.set()
            cleared = await self.storage.mark_all_pending_seen(user_id=uid)
            self.engine.events.emit("state_changed", {"queue_cleared": cleared}, user_id=uid)
            await safe_edit(
                cb.message,
                f"✅ Очередь очищена ({cleared} вакансий отмечены как просмотренные).",
                InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="🎛 Панель управления", callback_data="ui:home")]]
                ),
            )
            await cb.answer("Очередь очищена")
            return

        if data in ("q:more", "q:all"):
            # Атомарная защита от повторных/многократных нажатий (без await между проверкой и захватом!)
            if uid in self._queue_sending:
                await cb.answer("⏳ Очередь уже отправляется — подождите или нажмите «⏹ Остановить».")
                return

            send_all = data == "q:all"
            max_to_send = None if send_all else cfg.max_send_per_cycle

            self._queue_sending.add(uid)
            cancel_ev = asyncio.Event()
            self._queue_cancel[uid] = cancel_ev

            try:
                total_pending = await self.storage.count_pending(uid)
                if total_pending <= 0:
                    self._queue_sending.discard(uid)
                    self._queue_cancel.pop(uid, None)
                    await safe_edit(cb.message, "✅ В очереди больше нет новых вакансий.")
                    await cb.answer("Очередь пуста")
                    return

                target_n = total_pending if send_all else min(total_pending, cfg.max_send_per_cycle)
                await cb.answer(f"📬 Отправляю {target_n} вакансий...")

                # Сразу убираем кнопки «Показать 10 / Все» со старого сообщения, чтобы их нельзя было нажать повторно
                stop_kb = InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="⏹ Остановить отправку", callback_data="q:stop")]]
                )
                label = f"всю очередь ({total_pending} шт.)" if send_all else f"{target_n} из {total_pending} в очереди"
                await safe_edit(cb.message, f"⏳ <b>Отправляю {label}…</b>", stop_kb)

                task = asyncio.create_task(
                    self._drain_queue_worker(
                        uid=uid,
                        chat_id=chat_id,
                        status_msg=cb.message,
                        cfg=cfg,
                        max_to_send=max_to_send,
                        cancel_ev=cancel_ev,
                    ),
                    name=f"queue-drain-u{uid}",
                )
                tasks_bag = getattr(self.app, "_tasks", None)
                if isinstance(tasks_bag, set):
                    tasks_bag.add(task)
                    task.add_done_callback(tasks_bag.discard)
            except Exception:
                self._queue_sending.discard(uid)
                self._queue_cancel.pop(uid, None)
                raise

    async def _drain_queue_worker(
        self,
        *,
        uid: int,
        chat_id: int,
        status_msg: Message,
        cfg: Settings,
        max_to_send: int | None,
        cancel_ev: asyncio.Event,
    ) -> None:
        """Последовательно отправляет очередь без дублей, фиксируя каждую карточку в SQLite сразу после отправки."""
        sent_count = 0
        skipped_count = 0
        failed_delivery = False
        seen_in_run: set[str] = set()
        bot = self.app.bot

        try:
            if bot is None:
                return
            blocked = await self.storage.get_blocked_company_norms(uid)

            while not cancel_ev.is_set():
                if max_to_send is not None and sent_count >= max_to_send:
                    break

                chunk = await self.storage.get_pending(limit=100, user_id=uid)
                chunk = [v for v in chunk if v.dedup_id not in seen_in_run]
                if not chunk:
                    break

                progressed = False
                for vac in chunk:
                    if cancel_ev.is_set():
                        break
                    if max_to_send is not None and sent_count >= max_to_send:
                        break
                    seen_in_run.add(vac.dedup_id)

                    if not allowed(vac, cfg, blocked_companies=blocked):
                        await self.storage.mark_skipped([vac.dedup_id], user_id=uid)
                        skipped_count += 1
                        progressed = True
                        continue

                    ok = await send_vacancy(bot, chat_id, vac)
                    if not ok:
                        failed_delivery = True
                        break

                    # Фиксируем сразу после успешной доставки — повторов быть не может даже при остановке/сбое
                    await self.storage.mark_sent([vac.dedup_id], user_id=uid)
                    sent_count += 1
                    progressed = True

                    if cfg.tg_pause > 0 and (max_to_send is None or sent_count < max_to_send):
                        try:
                            await asyncio.wait_for(cancel_ev.wait(), timeout=cfg.tg_pause)
                            break
                        except asyncio.TimeoutError:
                            pass

                if failed_delivery or not progressed:
                    break
        except Exception as exc:
            log.warning("Ошибка отправки очереди user=%d: %s", uid, exc)
        finally:
            self._queue_sending.discard(uid)
            self._queue_cancel.pop(uid, None)
            self.engine.events.emit(
                "state_changed",
                {"sent_from_queue": sent_count, "queue_pruned": skipped_count},
                user_id=uid,
            )
            left = await self.storage.count_pending(uid)
            skipped_note = f" (отсеяно по фильтрам: {skipped_count})" if skipped_count else ""

            if cancel_ev.is_set():
                top_txt = f"⏹ <b>Отправка остановлена.</b> Успели отправить: {sent_count}{skipped_note}."
            elif sent_count == 0 and skipped_count > 0:
                top_txt = f"🧹 Отсеяно устаревших по текущим фильтрам: {skipped_count}."
            elif failed_delivery:
                top_txt = f"⚠️ Отправка прервана (ошибка Telegram). Отправлено: {sent_count}{skipped_note}."
            else:
                top_txt = f"📬 Из очереди отправлено: <b>{sent_count}</b>{skipped_note}."

            if left > 0:
                if sent_count > 0 and bot is not None:
                    # Удаляем верхнее временное сообщение и отправляем свежее В САМЫЙ НИЗ под карточками
                    try:
                        await status_msg.delete()
                    except Exception:
                        await safe_edit(status_msg, top_txt)
                    try:
                        await bot.send_message(
                            chat_id,
                            f"{top_txt}\n📦 <b>В очереди осталось ещё {left} вакансий</b>",
                            parse_mode=ParseMode.HTML,
                            reply_markup=queue_action_markup(left, cfg.max_send_per_cycle, include_home=True),
                        )
                    except Exception as exc:
                        log.warning("Не удалось отправить футер очереди: %s", exc)
                else:
                    await safe_edit(
                        status_msg,
                        f"{top_txt}\n📦 <b>В очереди осталось: {left}.</b>",
                        queue_action_markup(left, cfg.max_send_per_cycle, include_home=True),
                    )
            else:
                done_kb = InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="🎛 Панель управления", callback_data="ui:home")]]
                )
                if sent_count > 0 and bot is not None:
                    try:
                        await status_msg.delete()
                    except Exception:
                        await safe_edit(status_msg, top_txt)
                    try:
                        await bot.send_message(
                            chat_id,
                            f"✅ <b>Очередь полностью разобрана</b> ({sent_count} шт.{skipped_note}).",
                            parse_mode=ParseMode.HTML,
                            reply_markup=done_kb,
                        )
                    except Exception as exc:
                        log.warning("Не удалось отправить итог очереди: %s", exc)
                else:
                    await safe_edit(status_msg, f"✅ {top_txt} Очередь полностью разобрана.", done_kb)
