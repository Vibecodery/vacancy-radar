"""Рендер экранов интерактивной панели Telegram (мультипользовательский + Админка)."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, WebAppInfo

from app.bot.notifier import SOURCE_ICONS, SOURCE_LABELS, STAGE_SHORT
from app.config import Settings, is_quiet_now
from app.core.filters import canon_city
from app.parsers import PARSERS

if TYPE_CHECKING:  # pragma: no cover
    from app.core.engine import MonitoringEngine

CITY_PRESETS: tuple[tuple[str, str], ...] = (
    ("Киев", "Киев"),
    ("Удалённо", "удалённо"),
    ("Львов", "Львов"),
    ("Харьков", "Харьков"),
    ("Одесса", "Одесса"),
    ("Днепр", "Днепр"),
    ("Запорожье", "Запорожье"),
    ("Винница", "Винница"),
    ("Вся Украина", "вся Украина"),
)

SALARY_PRESETS: tuple[tuple[str, int], ...] = (
    ("Любая", 0),
    ("20 000+", 20000),
    ("30 000+", 30000),
    ("50 000+", 50000),
    ("70 000+", 70000),
    ("100 000+", 100000),
)

QUIET_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("23:00 – 08:00", "23:00", "08:00"),
    ("22:00 – 08:00", "22:00", "08:00"),
    ("00:00 – 09:00", "00:00", "09:00"),
    ("23:00 – 09:00", "23:00", "09:00"),
)

EMPLOYMENT_PRESETS: tuple[tuple[str, str], ...] = (
    ("Полная занятость", "полная"),
    ("Частичная / подработка", "частичная"),
    ("Удалёнка", "удалёнка"),
    ("Гибрид", "гибрид"),
)

SAVED_PER_PAGE = 5
CRM_PER_PAGE = 4
SEARCH_PER_PAGE = 6

BTN_HOME = "🎛 Панель"
BTN_SEARCH = "🔍 Поиск"
BTN_CHECK = "🔄 Проверить"
BTN_FILTERS = "🎯 Фильтры"
BTN_CITIES = "🏙 Города"
BTN_SALARY = "💰 Зарплата"
BTN_SAVED = "⭐ Избранное"
BTN_CRM = "📋 Отклики"
BTN_STATS = "📊 Статистика"


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    """Постоянная компактная нижняя клавиатура под полем ввода."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_HOME), KeyboardButton(text=BTN_SEARCH), KeyboardButton(text=BTN_CHECK)],
            [KeyboardButton(text=BTN_FILTERS), KeyboardButton(text=BTN_CITIES), KeyboardButton(text=BTN_SALARY)],
            [KeyboardButton(text=BTN_SAVED), KeyboardButton(text=BTN_CRM), KeyboardButton(text=BTN_STATS)],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Нажмите кнопку ниже…",
    )


def flag_icon(value: bool) -> str:
    return "✅" if value else "⬜"


def fmt_salary_min(value: float) -> str:
    return f"от {value:,.0f} грн".replace(",", " ") if value > 0 else "не важно"


async def render_home(engine: "MonitoringEngine", user_id: int | None = None) -> tuple[str, InlineKeyboardMarkup]:
    uid = engine.storage.admin_user_id if user_id is None else int(user_id)
    user = await engine.storage.get_user(uid)
    cfg = engine.storage.build_user_settings(user, engine.cfg) if user else engine.cfg
    is_admin = bool(user and user["role"] == "admin")
    is_paused = bool(user["paused"]) if user else engine.paused
    if uid == engine.storage.admin_user_id and engine.paused:
        is_paused = True

    stats = await engine.storage.dashboard_stats(uid)
    crm = stats.get("crm") or {"total": 0}

    if is_paused:
        state = "⏸ <b>На паузе</b>"
    elif is_quiet_now(cfg):
        state = f"🌙 <b>Тихие часы</b> (до {cfg.quiet_end})"
    else:
        state = "🟢 <b>Активен</b>"

    interval = max(30.0, engine.cfg.check_interval)
    kws = ", ".join(cfg.keywords) if cfg.keywords else "любые"
    excl = ", ".join(cfg.exclude) if cfg.exclude else "—"
    cities = ", ".join(cfg.cities) if cfg.cities else "вся Украина"
    sources = " · ".join(
        f"{SOURCE_ICONS.get(p.SOURCE, '')} {p.NAME}"
        for p in PARSERS
        if p.SOURCE in cfg.enabled_sources
    ) or "—"

    flags: list[str] = []
    if cfg.no_cv:
        flags.append("без резюме")
    if cfg.no_experience:
        flags.append("без опыта")
    if cfg.disability:
        flags.append("инвалидность")
    if cfg.students:
        flags.append("студентам")
    if cfg.reservation:
        flags.append("бронирование")
    if cfg.no_agencies:
        flags.append("без агентств")
    if cfg.no_military:
        flags.append("без военных")
    if cfg.no_medical:
        flags.append("без медицины")
    if cfg.has_phone:
        flags.append("с тел.")
    if cfg.cross_source_dedup:
        flags.append("кросс-дедуп")
    if cfg.strict_salary:
        flags.append("строгая ЗП")
    if cfg.require_all_keywords:
        flags.append("все ключи")

    emp_str = ", ".join(cfg.employment) if cfg.employment else "любая"
    quiet_str = f"{cfg.quiet_start}–{cfg.quiet_end}" if cfg.quiet_enabled else "выкл"
    role_badge = "👑" if is_admin else "👤"
    u_name = html.escape((user and user["display_name"]) or "Профиль")

    lines = [
        f"🎛 <b>Панель Vacancy Radar</b>  |  {state}",
        f"{role_badge} <b>{u_name}</b> · ⏱ ~{interval:.0f}с · 📤 Сег.: <b>{stats['today_sent']}</b> · ⭐ <b>{stats['saved']}</b> · 📋 <b>{crm['total']}</b>",
        "",
        f"🔑 <b>Ключи:</b> {html.escape(kws)}",
        f"🚫 <b>Исключения:</b> {html.escape(excl)}",
        f"🏙 <b>Города:</b> {html.escape(cities)}",
        f"💰 <b>Зарплата:</b> {html.escape(fmt_salary_min(cfg.salary_min))} · 📊 <b>Занятость:</b> {html.escape(emp_str)}",
        f"📡 <b>Источники:</b> {sources}",
        f"🎯 <b>Фильтры:</b> {html.escape(', '.join(flags) if flags else 'стандарт')} · 🌙 {quiet_str}",
    ]
    if stats["pending"] > 0:
        lines.append(f"\n📦 <b>В очереди отправки:</b> {stats['pending']} вакансий")
    if engine.cfg.web_enabled:
        if engine.cfg.web_public_url.startswith("https://"):
            pub = engine.cfg.web_public_url
            lines.append(f'\n📱 <b>Сайт / Mini App:</b> <a href="{html.escape(pub)}">{html.escape(pub)}</a>')
        elif is_admin:
            local_url = f"http://{engine.cfg.web_host}:{engine.cfg.web_port}"
            lines.append(f"\n🌐 <b>Web-дашборд:</b> {html.escape(local_url)}")

    pause_btn = (
        InlineKeyboardButton(text="▶️ Возобновить", callback_data="ui:toggle_pause")
        if is_paused
        else InlineKeyboardButton(text="⏸ Пауза", callback_data="ui:toggle_pause")
    )
    rows: list[list[InlineKeyboardButton]] = []
    if engine.cfg.web_enabled and engine.cfg.web_public_url.startswith("https://"):
        rows.append(
            [
                InlineKeyboardButton(
                    text="📱 Открыть Mini App",
                    web_app=WebAppInfo(url=engine.cfg.web_public_url),
                )
            ]
        )
    rows.extend(
        [
            [InlineKeyboardButton(text="🔄 Проверить сейчас", callback_data="ui:check"), pause_btn],
            [
                InlineKeyboardButton(text=f"⭐ Избранное ({stats['saved']})", callback_data="ui:saved:0"),
                InlineKeyboardButton(text=f"📋 Отклики ({crm['total']})", callback_data="ui:crm:0"),
            ],
            [
                InlineKeyboardButton(text="🎯 Фильтры", callback_data="ui:filters"),
                InlineKeyboardButton(text="🏙 Города", callback_data="ui:cities"),
            ],
            [
                InlineKeyboardButton(text="🔑 Ключи", callback_data="ui:keywords"),
                InlineKeyboardButton(text="🚫 Исключения", callback_data="ui:exclude"),
            ],
            [
                InlineKeyboardButton(text="💰 Зарплата", callback_data="ui:salary"),
                InlineKeyboardButton(text="📡 Источники", callback_data="ui:sources"),
            ],
            [
                InlineKeyboardButton(text=f"🌙 Тихие ({quiet_str})", callback_data="ui:quiet"),
                InlineKeyboardButton(text="📊 Статистика", callback_data="ui:stats"),
            ],
            [
                InlineKeyboardButton(text="🔍 Поиск по базе", callback_data="ui:ask:db_search"),
                InlineKeyboardButton(
                    text=f"⛔ ЧС компаний ({stats['blocked_companies']})",
                    callback_data="ui:blacklist",
                ),
            ],
        ]
    )
    if is_admin:
        all_users = await engine.storage.list_users()
        pending_u = sum(1 for u in all_users if u["status"] == "pending")
        badge = f" (+{pending_u} заяв.)" if pending_u else f" ({len(all_users)})"
        rows.append([InlineKeyboardButton(text=f"👑 Админка · Юзеры и инвайты{badge}", callback_data="ui:admin")])
    if stats["pending"] > 0:
        insert_pos = 2 if (engine.cfg.web_enabled and engine.cfg.web_public_url.startswith("https://")) else 1
        pend = int(stats["pending"])
        if pend > cfg.max_send_per_cycle:
            q_row = [
                InlineKeyboardButton(text=f"📬 Показать {cfg.max_send_per_cycle}", callback_data="q:more"),
                InlineKeyboardButton(text=f"📨 Все ({pend})", callback_data="q:all"),
                InlineKeyboardButton(text="✅ Пропустить", callback_data="q:clear"),
            ]
        else:
            q_row = [
                InlineKeyboardButton(text=f"📨 Показать все ({pend})", callback_data="q:all"),
                InlineKeyboardButton(text="✅ Пропустить", callback_data="q:clear"),
            ]
        rows.insert(insert_pos, q_row)
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_filters(engine: "MonitoringEngine", cfg: Settings | None = None) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    emp_str = ", ".join(c.employment) if c.employment else "любая"
    text = (
        "🎯 <b>Фильтры и режимы поиска</b>\n\n"
        f"📊 Занятость: <b>{html.escape(emp_str)}</b>\n"
        "Нажимайте на кнопки для мгновенного переключения — сохраняется только для вашего профиля."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"{flag_icon(c.no_cv)} 📄 Без резюме (Work / robota / OLX)", callback_data="ui:f:nocv")],
            [InlineKeyboardButton(text=f"{flag_icon(c.no_experience)} 🌱 Без опыта (Work / robota / OLX)", callback_data="ui:f:noexp")],
            [InlineKeyboardButton(text=f"{flag_icon(c.disability)} ♿ Людям с инвалидностью (все 3)", callback_data="ui:f:disab")],
            [
                InlineKeyboardButton(text=f"{flag_icon(c.students)} 🎓 Студентам", callback_data="ui:f:stud"),
                InlineKeyboardButton(text=f"{flag_icon(c.reservation)} 🛡️ Бронь", callback_data="ui:f:resv"),
            ],
            [InlineKeyboardButton(text=f"{flag_icon(c.no_military)} 🪖 Без военных (ЗСУ / ТрО / в/ч)", callback_data="ui:f:nomil")],
            [InlineKeyboardButton(text=f"{flag_icon(c.no_medical)} 🏥 Без медицины (врачи / аптеки)", callback_data="ui:f:nomed")],
            [
                InlineKeyboardButton(text=f"{flag_icon(c.no_agencies)} 🏢 Без агентств", callback_data="ui:f:noag"),
                InlineKeyboardButton(text=f"{flag_icon(c.has_phone)} 📞 С тел. (Work)", callback_data="ui:f:phone"),
            ],
            [
                InlineKeyboardButton(text=f"{flag_icon(c.cross_source_dedup)} Кросс-дедуп", callback_data="ui:f:cross"),
                InlineKeyboardButton(text=f"{flag_icon(c.strict_salary)} Только с ЗП", callback_data="ui:f:strict"),
            ],
            [InlineKeyboardButton(text=f"{flag_icon(c.require_all_keywords)} Требовать ВСЕ ключевые слова", callback_data="ui:f:allkw")],
            [
                InlineKeyboardButton(text="📊 Тип занятости", callback_data="ui:employment"),
                InlineKeyboardButton(text="✍️ Шаблон отклика", callback_data="ui:template"),
            ],
            [InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")],
        ]
    )
    return text, kb


def render_employment(engine: "MonitoringEngine", cfg: Settings | None = None) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    active = {e.casefold().replace("ё", "е") for e in c.employment}
    cur = ", ".join(c.employment) if c.employment else "любая (без фильтра)"
    text = (
        f"📊 <b>Тип занятости</b>\n\n"
        f"Сейчас: <b>{html.escape(cur)}</b>\n\n"
        "Передаётся нативно на Work.ua и OLX и проверяется фильтром бота."
    )
    rows: list[list[InlineKeyboardButton]] = []
    for label, val in EMPLOYMENT_PRESETS:
        is_on = val.replace("ё", "е") in active
        rows.append([InlineKeyboardButton(text=f"{flag_icon(is_on)} {label}", callback_data=f"ui:emp:{val}")])
    rows.append([InlineKeyboardButton(text="🗑 Сбросить (любая)", callback_data="ui:emp:__clear__")])
    rows.append([InlineKeyboardButton(text="◀️ Назад к фильтрам", callback_data="ui:filters")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def render_template(engine: "MonitoringEngine", cfg: Settings | None = None) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    tpl = c.reply_template or "— (не задан)"
    text = (
        "✍️ <b>Шаблон быстрого отклика (визитка без резюме)</b>\n\n"
        f"<code>{html.escape(tpl)}</code>\n\n"
        "Подстановки: <code>{title}</code> (название вакансии) и <code>{company}</code>.\n"
        "Нажмите кнопку <b>✍️ Отклик</b> под любой вакансией в Telegram или <b>📋 Отклик</b> в Mini App."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✏️ Изменить шаблон", callback_data="ui:ask:tpl_set")],
            [InlineKeyboardButton(text="◀️ Назад к фильтрам", callback_data="ui:filters")],
        ]
    )
    return text, kb


def render_quiet(engine: "MonitoringEngine", cfg: Settings | None = None) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    now_note = " (сейчас активны — уведомления копятся в очередь)" if is_quiet_now(c) else ""
    text = (
        f"🌙 <b>Тихие часы</b>\n\n"
        f"Статус: <b>{'включены' if c.quiet_enabled else 'выключены'}</b>{now_note}\n"
        f"Интервал: <b>{c.quiet_start} – {c.quiet_end}</b>\n\n"
        "Во время тихих часов парсер продолжает сохранять вакансии в ваш профиль, "
        "но не шлёт уведомления в Telegram. После окончания приходит 1 утренний дайджест."
    )
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"{flag_icon(c.quiet_enabled)} Тихие часы ({'вкл' if c.quiet_enabled else 'выкл'})",
                callback_data="ui:qt:toggle",
            )
        ]
    ]
    p_row: list[InlineKeyboardButton] = []
    for label, s_t, e_t in QUIET_PRESETS:
        mark = "✅ " if (c.quiet_start == s_t and c.quiet_end == e_t) else ""
        p_row.append(InlineKeyboardButton(text=f"{mark}{label}", callback_data=f"ui:qt:set:{s_t}-{e_t}"))
        if len(p_row) == 2:
            rows.append(p_row)
            p_row = []
    if p_row:
        rows.append(p_row)
    rows.append([InlineKeyboardButton(text="✏️ Ввести свой интервал", callback_data="ui:ask:quiet_set")])
    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def render_sources(
    engine: "MonitoringEngine",
    cfg: Settings | None = None,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    st_map = engine.status_for(user_id)
    lines = ["📡 <b>Активные источники</b>", "", "Отключённые сайты не опрашиваются для вашего профиля."]
    rows: list[list[InlineKeyboardButton]] = []
    for p in PARSERS:
        active = p.SOURCE in c.enabled_sources
        sh = st_map[p.SOURCE]
        mark = {"ok": "✅", "error": "❌"}.get(sh.state, "•")
        lines.append(f"{mark} <b>{p.NAME}</b>: {html.escape(sh.detail)}")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{flag_icon(active)} {SOURCE_ICONS.get(p.SOURCE, '')} {p.NAME}",
                    callback_data=f"ui:src:{p.SOURCE}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_cities(engine: "MonitoringEngine", cfg: Settings | None = None) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    current = ", ".join(c.cities) if c.cities else "вся Украина (без фильтра)"
    active_canon = {canon_city(x) for x in c.cities}
    active_low = {x.casefold() for x in c.cities}

    text = (
        f"🏙 <b>Города поиска</b>\n\n"
        f"Сейчас: <b>{html.escape(current)}</b>\n\n"
        "Нажмите на город или введите любой город Украины вручную."
    )
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for label, value in CITY_PRESETS:
        is_on = (
            value.casefold() in active_low
            or canon_city(value) in active_canon
            or (value == "удалённо" and any("удален" in x or "удалён" in x or "remote" in x for x in active_low))
        )
        row.append(InlineKeyboardButton(text=f"{flag_icon(is_on)} {label}", callback_data=f"ui:ct:{value}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(text="✏️ Ввести свой список", callback_data="ui:ask:city_set"),
            InlineKeyboardButton(text="🗑 Сбросить", callback_data="ui:ct:__clear__"),
        ]
    )
    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def render_salary(engine: "MonitoringEngine", cfg: Settings | None = None) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    text = (
        f"💰 <b>Минимальная зарплата</b>\n\n"
        f"Сейчас: <b>{html.escape(fmt_salary_min(c.salary_min))}</b>\n"
        f"Вакансии без указанной ЗП: <b>{'скрывать' if c.strict_salary else 'пропускать'}</b>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for label, amount in SALARY_PRESETS:
        mark = "✅ " if int(c.salary_min) == amount else ""
        row.append(InlineKeyboardButton(text=f"{mark}{label}", callback_data=f"ui:sal:{amount}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="✏️ Ввести сумму вручную", callback_data="ui:ask:sal_set")])
    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def render_words(
    engine: "MonitoringEngine",
    kind: str,
    cfg: Settings | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    c = cfg or engine.cfg
    is_kw = kind == "keywords"
    items = c.keywords if is_kw else c.exclude
    title = "🔑 Ключевые слова" if is_kw else "🚫 Слова-исключения"
    empty_note = "любые вакансии (фильтр выключен)" if is_kw else "нет исключений"
    chips = "  ".join(f"<code>{html.escape(w)}</code>" for w in items) if items else f"<i>{empty_note}</i>"
    text = f"<b>{title}</b>\n\n{chips}\n\nМожно вводить несколько фраз через запятую."
    prefix = "kw" if is_kw else "ex"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Добавить", callback_data=f"ui:ask:{prefix}_add"),
                InlineKeyboardButton(text="✏️ Заменить", callback_data=f"ui:ask:{prefix}_set"),
            ],
            [InlineKeyboardButton(text="🗑 Очистить список", callback_data=f"ui:clr:{prefix}")],
            [InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")],
        ]
    )
    return text, kb


async def render_saved(
    engine: "MonitoringEngine", page: int = 0, user_id: int | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    uid = engine.storage.admin_user_id if user_id is None else int(user_id)
    total = await engine.storage.count_saved(uid)
    max_page = max(0, (total - 1) // SAVED_PER_PAGE)
    page = max(0, min(page, max_page))
    items = await engine.storage.list_saved(limit=SAVED_PER_PAGE, offset=page * SAVED_PER_PAGE, user_id=uid)

    if not items:
        text = (
            "⭐ <b>Избранное пусто</b>\n\n"
            "Нажимайте <b>⭐ Сохранить</b> под любой вакансией, чтобы отложить её сюда."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")]]
        )
        return text, kb

    lines = [f"⭐ <b>Избранные вакансии</b> ({total} шт., стр. {page + 1}/{max_page + 1})", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for idx, item in enumerate(items, start=page * SAVED_PER_PAGE + 1):
        src = SOURCE_LABELS.get(item["source"], item["source"])
        title = html.escape(item["title"] or "Вакансия")
        url = item["url"]
        link = f'<a href="{html.escape(url)}">{title}</a>' if url else title
        meta_parts = [p for p in (item["company"], item["salary"], item["city"], src) if p]
        meta = html.escape(" · ".join(meta_parts))
        st_tag = f" [{STAGE_SHORT[item['stage']]}]" if item["stage"] in STAGE_SHORT else ""
        lines.append(f"{idx}. {link}{st_tag}\n    <i>{meta}</i>")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Убрать #{idx}: {(item['title'] or '')[:26]}",
                    callback_data=f"ui:rmsav:{page}:{item['key']}",
                )
            ]
        )

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"ui:saved:{page - 1}"))
    if page < max_page:
        nav.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"ui:saved:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def render_search(
    engine: "MonitoringEngine",
    query: str,
    page: int = 0,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    uid = engine.storage.admin_user_id if user_id is None else int(user_id)
    clean_q = (query or "").strip()
    if not clean_q:
        text = (
            "🔍 <b>Поиск по вашей базе</b>\n\n"
            "Нажмите «🔍 Новый поиск» и введите профессию, компанию или город."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔍 Новый поиск", callback_data="ui:ask:db_search")],
                [InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")],
            ]
        )
        return text, kb

    _, total = await engine.storage.list_vacancies(tab="all", q=clean_q, limit=1, offset=0, user_id=uid)
    if total == 0:
        text = (
            f"🔍 <b>Поиск:</b> <code>{html.escape(clean_q)}</code>\n\n"
            "В вашей базе пока ничего не найдено.\n"
            "<i>Попробуйте другое слово или несколько через запятую (например: продавец, кассир).</i>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔍 Другой запрос", callback_data="ui:ask:db_search")],
                [InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")],
            ]
        )
        return text, kb

    max_page = max(0, (total - 1) // SEARCH_PER_PAGE)
    page = max(0, min(page, max_page))
    items, _ = await engine.storage.list_vacancies(
        tab="all", q=clean_q, limit=SEARCH_PER_PAGE, offset=page * SEARCH_PER_PAGE, user_id=uid
    )

    lines = [
        f"🔍 <b>Поиск:</b> <code>{html.escape(clean_q)}</code> — найдено <b>{total}</b> (стр. {page + 1}/{max_page + 1})",
        "",
    ]
    for idx, item in enumerate(items, start=page * SEARCH_PER_PAGE + 1):
        s_icon = SOURCE_ICONS.get(item["source"], "🔎")
        src = SOURCE_LABELS.get(item["source"], item["source"])
        title = html.escape((item["title"] or "Вакансия")[:95])
        url = item["url"]
        link = f'<a href="{html.escape(url)}">{title}</a>' if url else title
        meta_parts = [p for p in (item["company"], item["salary"], item["city"], f"{s_icon} {src}") if p]
        meta = html.escape(" · ".join(meta_parts))
        marks: list[str] = []
        if item["saved"]:
            marks.append("⭐")
        if item["stage"] in STAGE_SHORT:
            marks.append(STAGE_SHORT[item["stage"]])
        tag = f" [{' '.join(marks)}]" if marks else ""
        lines.append(f"<b>{idx}.</b> {link}{tag}\n    <i>{meta}</i>")

    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"📬 Прислать карточками ({len(items)})",
                callback_data=f"ui:srchsend:{page}",
            )
        ]
    ]
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"ui:srch:{page - 1}"))
    if page < max_page:
        nav.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"ui:srch:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(
        [
            InlineKeyboardButton(text="🔍 Новый поиск", callback_data="ui:ask:db_search"),
            InlineKeyboardButton(text="◀️ Меню", callback_data="ui:home"),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def render_crm(
    engine: "MonitoringEngine", page: int = 0, user_id: int | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    uid = engine.storage.admin_user_id if user_id is None else int(user_id)
    counts = await engine.storage.crm_counts(uid)
    total = counts["total"]
    max_page = max(0, (total - 1) // CRM_PER_PAGE)
    page = max(0, min(page, max_page))
    items, _ = await engine.storage.list_crm(limit=CRM_PER_PAGE, offset=page * CRM_PER_PAGE, user_id=uid)

    if not items:
        text = (
            "📋 <b>Трекер откликов (мини-CRM) пуст</b>\n\n"
            "Нажмите <b>📨 Откликнулся</b> под любой вакансией в Telegram или выберите статус в Mini App."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")]]
        )
        return text, kb

    lines = [
        f"📋 <b>Мои отклики (CRM)</b> — стр. {page + 1}/{max_page + 1}",
        f"📨 {counts['applied']} · 🗓 Собес.: {counts['interview']} · 🎉 Оффер: {counts['offer']} · ❌ Отказ: {counts['rejected']}",
        "",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for idx, item in enumerate(items, start=page * CRM_PER_PAGE + 1):
        st_lbl = STAGE_SHORT.get(item["stage"], item["stage"])
        title = html.escape(item["title"] or "Вакансия")
        url = item["url"]
        link = f'<a href="{html.escape(url)}">{title}</a>' if url else title
        meta_parts = [p for p in (item["company"], item["salary"], item["city"]) if p]
        meta = html.escape(" · ".join(meta_parts))
        lines.append(f"<b>{idx}.</b> {st_lbl} — {link}")
        if meta:
            lines.append(f"    <i>{meta}</i>")
        if item["note"]:
            lines.append(f"    📝 {html.escape(item['note'][:120])}")

        key = item["key"]
        rows.append(
            [
                InlineKeyboardButton(text=f"#{idx} 📨", callback_data=f"ui:cs:{page}:applied:{key}"),
                InlineKeyboardButton(text="🗓", callback_data=f"ui:cs:{page}:interview:{key}"),
                InlineKeyboardButton(text="🎉", callback_data=f"ui:cs:{page}:offer:{key}"),
                InlineKeyboardButton(text="❌", callback_data=f"ui:cs:{page}:rejected:{key}"),
                InlineKeyboardButton(text="📝", callback_data=f"ui:cnote:{key}"),
                InlineKeyboardButton(text="🗑", callback_data=f"ui:cs:{page}:none:{key}"),
            ]
        )

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"ui:crm:{page - 1}"))
    if page < max_page:
        nav.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"ui:crm:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def render_blacklist(
    engine: "MonitoringEngine", user_id: int | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    uid = engine.storage.admin_user_id if user_id is None else int(user_id)
    items = await engine.storage.list_blocked_companies(uid)
    if not items:
        text = (
            "⛔ <b>Чёрный список компаний пуст</b>\n\n"
            "Нажимайте <b>🚫 Компания</b> под карточкой вакансии или добавьте название вручную."
        )
    else:
        lines = [f"⛔ <b>Заблокированные компании ({len(items)})</b>", ""]
        for idx, item in enumerate(items[:15], start=1):
            lines.append(f"{idx}. {html.escape(item['display_name'])}")
        text = "\n".join(lines)

    rows: list[list[InlineKeyboardButton]] = []
    for item in items[:10]:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"♻️ Разблокировать: {item['display_name'][:28]}",
                    callback_data=f"ui:unblk:{item['id']}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="➕ Добавить компанию", callback_data="ui:ask:blk_add")])
    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def render_stats(
    engine: "MonitoringEngine", user_id: int | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    uid = engine.storage.admin_user_id if user_id is None else int(user_id)
    user = await engine.storage.get_user(uid)
    cfg = engine.storage.build_user_settings(user, engine.cfg) if user else engine.cfg
    is_paused = bool(user["paused"]) if user else engine.paused
    stats = await engine.storage.dashboard_stats(uid)
    market = await engine.storage.market_analytics(
        user_id=uid,
        cfg=cfg,
        exclude_military=cfg.no_military,
        exclude_medical=cfg.no_medical,
    )
    ms = market.get("summary") or {}
    crm = stats.get("crm") or {"applied": 0, "interview": 0, "offer": 0, "rejected": 0}
    state = "⏸ пауза" if is_paused else ("🌙 тихие часы" if is_quiet_now(cfg) else "🟢 активен")
    st_map = engine.status_for(uid)

    def _uah(v: int) -> str:
        return f"{int(v):,}".replace(",", " ") + " грн"

    lines = [
        f"📊 <b>Статистика и рынок вакансий</b> ({state})",
        "",
        f"📦 Всего в базе: <b>{stats['total']}</b>  ·  📤 Сегодня: <b>{stats['today_sent']}</b>",
        f"⭐ Избранное: <b>{stats['saved']}</b>  ·  ⛔ Блок-лист: <b>{stats['blocked_companies']}</b>",
        f"📋 Воронка: 📨 {crm['applied']} · 🗓 {crm['interview']} · 🎉 {crm['offer']} · ❌ {crm['rejected']}",
    ]
    if ms.get("monthly_count", 0) > 0:
        lines.extend(
            [
                "",
                "💰 <b>Зарплаты по вашей базе (мес., без опечаток):</b>",
                f"• Медиана: <b>{_uah(ms['median'])}</b>  ·  Средняя: <b>{_uah(ms['avg'])}</b>",
                f"• Рыночный коридор (P25–P75): <b>{_uah(ms['p25'])} – {_uah(ms['p75'])}</b>",
                f"• С указанной ЗП: <b>{ms['with_salary_pct']}%</b> ({ms['with_salary']}/{ms['total']})"
                + (f"  ·  🛡 С бронью: <b>{ms['reservation_count']}</b>" if ms.get("reservation_count") else ""),
            ]
        )
        top_cats = [c for c in (market.get("categories") or []) if c["name"] != "📌 Прочее"][:4]
        if top_cats:
            lines.append("• <b>Топ сфер:</b>")
            for c in top_cats:
                med_s = _uah(c["median"]) if c["median"] else "без ЗП"
                lines.append(f"  {html.escape(c['name'])}: <b>{c['count']}</b> вак. · мед. <b>{med_s}</b>")

    lines.extend(["", "<b>Источники:</b>"])
    for p in PARSERS:
        sh = st_map[p.SOURCE]
        enabled = p.SOURCE in cfg.enabled_sources
        mark = "⏸" if not enabled else {"ok": "✅", "error": "❌"}.get(sh.state, "•")
        today_n = stats["today_by_source"].get(p.SOURCE, 0)
        total_n = stats["by_source"].get(p.SOURCE, 0)
        lines.append(f"{mark} <b>{p.NAME}</b>: {html.escape(sh.detail)} (сег: {today_n}, всего: {total_n})")

    max_day = max((d["total"] for d in stats["days"]), default=1) or 1
    lines.append("")
    lines.append("<b>Активность за 7 дней:</b>")
    for d in stats["days"]:
        bars = int(round((d["total"] / max_day) * 8))
        bar_str = "█" * bars + "░" * (8 - bars)
        lines.append(f"<code>{d['label']}</code> {bar_str} {d['total']} (отпр: {d['sent']})")

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="ui:stats"),
                InlineKeyboardButton(text="🚀 Проверить сейчас", callback_data="ui:check"),
            ],
            [InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")],
        ]
    )
    return "\n".join(lines), kb


async def render_admin(
    engine: "MonitoringEngine", bot_username: str = ""
) -> tuple[str, InlineKeyboardMarkup]:
    users = await engine.storage.list_users()
    invites = await engine.storage.list_invites()
    status_icon = {"active": "🟢", "pending": "⏳", "banned": "🚫"}

    lines = [f"👑 <b>Админка · Пользователи ({len(users)})</b>", ""]
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🎟 Создать инвайт-код", callback_data="adm:newinv")]
    ]

    for u in users[:12]:
        uid = int(u["id"])
        icon = "👑" if u["role"] == "admin" else status_icon.get(u["status"], "•")
        cities = ", ".join((u["settings"].get("cities") or [])[:3]) or "вся Укр."
        un = f" (@{u['username']})" if u["username"] else ""
        tg = f" · TG" if u["telegram_id"] else ""
        lines.append(f"{icon} <b>#{uid} {html.escape(u['display_name'])}</b>{html.escape(un)}{tg} — <i>{html.escape(cities)}</i>")

        if u["role"] != "admin":
            btn_row: list[InlineKeyboardButton] = []
            short = u["display_name"][:14]
            if u["status"] == "pending":
                btn_row.append(InlineKeyboardButton(text=f"✅ Одобрить {short}", callback_data=f"adm:approve:{uid}"))
                btn_row.append(InlineKeyboardButton(text="❌ Откл.", callback_data=f"adm:reject:{uid}"))
            elif u["status"] == "active":
                btn_row.append(InlineKeyboardButton(text=f"🚫 Бан {short}", callback_data=f"adm:ban:{uid}"))
                btn_row.append(InlineKeyboardButton(text="🗑 Удалить", callback_data=f"adm:del:{uid}"))
            else:
                btn_row.append(InlineKeyboardButton(text=f"♻️ Разбан {short}", callback_data=f"adm:unban:{uid}"))
                btn_row.append(InlineKeyboardButton(text="🗑 Удалить", callback_data=f"adm:del:{uid}"))
            rows.append(btn_row)

    if invites:
        lines.append("")
        lines.append(f"<b>Активные инвайты ({len(invites)}):</b>")
        for inv in invites[:5]:
            code = inv["code"]
            link = f"https://t.me/{bot_username}?start=inv_{code}" if bot_username else ""
            if link:
                lines.append(f"• <code>{code}</code> — {link}")
            else:
                lines.append(f"• <code>{code}</code> ({inv['uses']}/{inv['max_uses']})")

    rows.append([InlineKeyboardButton(text="◀️ Назад в меню", callback_data="ui:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)
