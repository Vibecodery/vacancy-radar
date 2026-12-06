"""Формирование карточек вакансий и отправка уведомлений в Telegram."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import TYPE_CHECKING

from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from app.core.models import Vacancy

if TYPE_CHECKING:  # pragma: no cover
    from aiogram import Bot

log = logging.getLogger("vacancy.notify")

SOURCE_LABELS = {"workua": "Work.ua", "rabota": "robota.ua", "olx": "OLX"}
SOURCE_ICONS = {"workua": "🔵", "rabota": "🟣", "olx": "🟢"}
STAGE_LABELS = {
    "": "📨 Откликнулся",
    "applied": "✅ Откликнулся",
    "interview": "🗓 Собеседование",
    "offer": "🎉 Оффер",
    "rejected": "❌ Отказ",
}
STAGE_SHORT = {
    "applied": "📨 Откликнулся",
    "interview": "🗓 Собеседование",
    "offer": "🎉 Оффер",
    "rejected": "❌ Отказ",
}
REMOTE_HINTS = ("удалён", "удален", "віддален", "дистанц", "remote")
MAX_MESSAGE_LEN = 950


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def format_message(vac: Vacancy) -> str:
    """Карточка вакансии в HTML с безопасным экранированием и сворачиваемым описанием."""
    title = _clip(vac.title or "Вакансия", 120)
    company = _clip(vac.company or "—", 90)
    has_salary = bool((vac.salary or "").strip())
    salary = _clip(vac.salary or "не указана", 80)
    city = _clip(vac.city or "—", 70)
    if vac.remote and not any(tok in city.casefold() for tok in REMOTE_HINTS):
        city = f"{city} · удалённо" if city != "—" else "Удалённо"
    employment = _clip(vac.employment, 100) if vac.employment else ""
    desc = _clip(vac.description, 260) if vac.description else ""
    when = _clip(vac.published or "только что", 40)
    source = SOURCE_LABELS.get(vac.source, vac.source)
    s_icon = SOURCE_ICONS.get(vac.source, "🔎")

    def _build(t: str, co: str, sal: str, emp: str, snippet: str) -> str:
        sal_line = f"💰 <b>{html.escape(sal)}</b>" if has_salary else f"💰 {html.escape(sal)}"
        lines = [
            f"💼 <b>{html.escape(t)}</b>",
            f"🏢 {html.escape(co)}",
            sal_line,
            f"📍 {html.escape(city)}",
        ]
        if emp:
            lines.append(f"📋 {html.escape(emp)}")
        if snippet:
            lines.append(f"<blockquote expandable>{html.escape(snippet)}</blockquote>")
        lines.append(f"🕒 {html.escape(when)} · {s_icon} {html.escape(source)}")
        return "\n".join(lines)

    text = _build(title, company, salary, employment, desc)
    if len(text) > MAX_MESSAGE_LEN and desc:
        text = _build(title, company, salary, employment, _clip(desc, 140))
    if len(text) > MAX_MESSAGE_LEN and desc:
        text = _build(title, company, salary, employment, "")
    if len(text) > MAX_MESSAGE_LEN and employment:
        text = _build(title, company, salary, "", "")
    for t_lim, co_lim, sal_lim in ((80, 60, 60), (50, 40, 40), (30, 25, 30)):
        if len(text) <= MAX_MESSAGE_LEN:
            break
        text = _build(_clip(title, t_lim), _clip(company, co_lim), _clip(salary, sal_lim), "", "")
    return text


def vacancy_markup(
    vac: Vacancy,
    *,
    saved: bool = False,
    company_blocked: bool = False,
    stage: str = "",
) -> InlineKeyboardMarkup:
    key = vac.dedup_id
    rows: list[list[InlineKeyboardButton]] = []
    if vac.url:
        rows.append([InlineKeyboardButton(text="🔗 Открыть вакансию", url=vac.url)])

    rows.append(
        [
            InlineKeyboardButton(
                text="⭐ В избранном" if saved else "⭐ Сохранить",
                callback_data=f"v:save:{key}",
            ),
            InlineKeyboardButton(
                text=STAGE_LABELS.get(stage, "📨 Откликнулся"),
                callback_data=f"v:apply:{key}",
            ),
        ]
    )

    row_extra: list[InlineKeyboardButton] = [
        InlineKeyboardButton(text="✍️ Отклик", callback_data=f"v:tpl:{key}"),
    ]
    if vac.company:
        row_extra.append(
            InlineKeyboardButton(
                text="♻️ Разблок." if company_blocked else "🚫 Компания",
                callback_data=f"v:unblk:{key}" if company_blocked else f"v:blk:{key}",
            )
        )
    row_extra.append(InlineKeyboardButton(text="✖ Скрыть", callback_data=f"v:hide:{key}"))
    rows.append(row_extra)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_vacancy(bot: "Bot", chat_id: int, vac: Vacancy) -> bool:
    text = format_message(vac)
    markup = vacancy_markup(vac)
    preview = LinkPreviewOptions(is_disabled=True)

    for attempt in range(1, 6):
        try:
            await bot.send_message(
                chat_id,
                text,
                parse_mode=ParseMode.HTML,
                link_preview_options=preview,
                reply_markup=markup,
            )
            return True
        except TelegramRetryAfter as exc:
            wait = exc.retry_after + 1
            log.warning("Лимит Telegram: пауза %d сек", wait)
            await asyncio.sleep(wait)
        except (TelegramNetworkError, TelegramServerError) as exc:
            log.warning("Временная ошибка Telegram (%s, попытка %d/5): %s", vac.dedup_id, attempt, exc)
            await asyncio.sleep(2.0 * attempt)
        except TelegramForbiddenError:
            log.error("Бот заблокирован в чате %s — останавливаю рассылку.", chat_id)
            return False
        except TelegramBadRequest as exc:
            log.error("Telegram отклонил сообщение (%s): %s", vac.dedup_id, exc)
            return False

    log.error("Сообщение о %s не уходит после 5 попыток", vac.dedup_id)
    return False


def queue_action_markup(
    pending_count: int,
    batch_limit: int,
    *,
    include_home: bool = True,
) -> InlineKeyboardMarkup:
    """Клавиатура управления накопленной очередью: «Показать N», «Показать все», «Пропустить»."""
    rows: list[list[InlineKeyboardButton]] = []
    if pending_count > batch_limit:
        rows.append(
            [
                InlineKeyboardButton(text=f"📬 Показать ещё {batch_limit}", callback_data="q:more"),
                InlineKeyboardButton(text=f"📨 Показать все ({pending_count})", callback_data="q:all"),
            ]
        )
    else:
        rows.append([InlineKeyboardButton(text=f"📨 Показать все ({pending_count})", callback_data="q:all")])

    bottom: list[InlineKeyboardButton] = [InlineKeyboardButton(text="✅ Пропустить все", callback_data="q:clear")]
    if include_home:
        bottom.append(InlineKeyboardButton(text="🎛 Панель", callback_data="ui:home"))
    rows.append(bottom)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_overflow_notice(bot: "Bot", chat_id: int, pending_count: int, batch_limit: int) -> None:
    text = (
        f"📦 <b>В очереди ещё {pending_count} новых вакансий</b>\n"
        f"Чтобы не заспамить чат, за цикл отправлено {batch_limit} самых свежих."
    )
    markup = queue_action_markup(pending_count, batch_limit, include_home=True)
    try:
        await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as exc:
        log.warning("Не удалось отправить уведомление об очереди: %s", exc)


async def send_quiet_digest(bot: "Bot", chat_id: int, pending_count: int, batch_limit: int) -> None:
    text = (
        f"🌅 <b>Тихие часы закончились!</b>\n"
        f"За это время накопилось <b>{pending_count}</b> новых вакансий.\n"
        f"Нажмите кнопку ниже, чтобы посмотреть их в чате или пропустить."
    )
    markup = queue_action_markup(pending_count, batch_limit, include_home=True)
    try:
        await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as exc:
        log.warning("Не удалось отправить утренний дайджест: %s", exc)
