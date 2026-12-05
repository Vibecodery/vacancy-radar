"""Аналитика рынка вакансий: честные зарплаты (медиана, P25–P75, гистограмма), сферы и топы."""

from __future__ import annotations

from collections import Counter, defaultdict
import re
import statistics
from typing import Any

from app.config import ALL_SOURCES, Settings
from app.core.filters import (
    SALARY_NUM_RE,
    is_medical_vacancy,
    is_military_vacancy,
    norm_text,
)
from app.core.models import Vacancy

# Вакансии с почасовой/дневной оплатой или очевидной опечаткой (> 250к грн) не должны искажать месячную статистику
MIN_MONTHLY_UAH = 5_000.0
MAX_MONTHLY_UAH = 250_000.0

_NON_MONTHLY_RE = re.compile(
    r"(?:за\s+|в\s+|/\s*)(?:годину|год\.?|час|зміну|смену|день|добу|сутки|тиждень|неделю)"
    r"|щоденн\w*\s+оплат|ежедневн\w*\s+оплат|погодинн\w*|почасов\w*",
    re.IGNORECASE,
)
_RESERVATION_RE = re.compile(r"\b(?:брон(?:юван|ирован|ь)\w*|відстрочк\w*|отсрочк\w*)\b", re.IGNORECASE)

_SALARY_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("< 15к", 0.0, 15_000.0),
    ("15–20к", 15_000.0, 20_000.0),
    ("20–25к", 20_000.0, 25_000.0),
    ("25–30к", 25_000.0, 30_000.0),
    ("30–40к", 30_000.0, 40_000.0),
    ("40–50к", 40_000.0, 50_000.0),
    ("50–70к", 50_000.0, 70_000.0),
    ("70к+", 70_000.0, 1e12),
)

_CATEGORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "🚛 Водители и логистика",
        re.compile(
            r"\b(?:водій\w*|водител\w*|кур['’]?єр\w*|курьер\w*|експедитор\w*|экспедитор\w*"
            r"|логіст\w*|логист\w*|далекобійник\w*|дальнобойщик\w*|автокран\w*|тракторист\w*"
            r"|машиніст\w*|машинист\w*|навантажувач\w*|погрузчик\w*|таксист\w*|диспетчер\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "🛒 Продажи и ритейл",
        re.compile(
            r"\b(?:продавец\w*|продавець\w*|продавц\w*|продавч\w*|касир\w*|кассир\w*|консультант\w*"
            r"|менеджер\w*\s+(?:з|по)\s+продаж\w*|мерчендайзер\w*|торгов\w*\s+представ\w*"
            r"|торгов\w*\s+агент\w*|рієлтор\w*|риелтор\w*|приймальник\w*\s+товар\w*|товарознав\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "📦 Склад и грузчики",
        re.compile(
            r"\b(?:комірник\w*|кладовщик\w*|вантажник\w*|грузчик\w*|комплектувальн\w*|комплектовщ\w*"
            r"|пакувальн\w*|упаковщ\w*|фасувальн\w*|фасовщ\w*|різноробоч\w*|разнорабоч\w*"
            r"|підсобн\w*|подсобн\w*|працівник\w*\s+склад\w*|работник\w*\s+склад\w*|на\s+склад\b|складськ\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "🔧 Производство и авто",
        re.compile(
            r"\b(?:зварювальн\w*|сварщик\w*|слюсар\w*|слесар\w*|електрик\w*|электрик\w*"
            r"|електромонтер\w*|электромонтер\w*|електромонтажник\w*|электромонтажник\w*"
            r"|токар\w*|фрезерувальн\w*|фрезеровщ\w*|механік\w*|механик\w*|автомеханік\w*"
            r"|автослюсар\w*|автослесар\w*|шиномонтаж\w*|швачк\w*|швея|швеї|оператор\w*\s+(?:лінії|верстат\w*|виробництв\w*)"
            r"|технолог\w*|інженер\w*|инженер\w*|стропальник\w*|такелажник\w*|монтажник\w*\s+обладнан\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "🏗 Строительство и ремонт",
        re.compile(
            r"\b(?:будівельн\w*|строител\w*|монтажник\w*|маляр\w*|штукатур\w*|плиточник\w*"
            r"|сантехнік\w*|сантехник\w*|бригадир\w*|прораб\w*|виконроб\w*|ремонтник\w*"
            r"|покрівельник\w*|кровельщик\w*|бетоняр\w*|арматурник\w*|кошторисник\w*|сметчик\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "🍳 Общепит и кухня",
        re.compile(
            r"\b(?:кухар\w*|повар\w*|барист\w*|офіціант\w*|официант\w*|пекар\w*|кондитер\w*"
            r"|сушист\w*|піцайоло|пиццайоло|кухонн\w*|посудомий\w*|посудомой\w*|бармен\w*|шаурм\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "💻 Офис, админ и IT",
        re.compile(
            r"\b(?:адміністратор\w*|администратор\w*|бухгалтер\w*|менеджер\w*|оператор\w*\s+(?:пк|кол|call|чат)"
            r"|офіс[\s-]*менеджер\w*|офис[\s-]*менеджер\w*|секретар\w*|юрист\w*|hr\b|рекрутер\w*"
            r"|smm\b|маркетолог\w*|дизайнер\w*|розробник\w*|разработчик\w*|програміст\w*|программист\w*"
            r"|python\b|backend\b|frontend\b|контент[\s-]*менеджер\w*|аналітик\w*|аналитик\w*"
            r"|діловод\w*|інспектор\w*|инспектор\w*|спеціаліст\w*\s+(?:групи|відділу|підтримки)|оператор\w*\s+почт\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "🛡 Охрана и уборка",
        re.compile(
            r"\b(?:охорон\w*|охран\w*|сторож\w*|прибиральн\w*|уборщ\w*|двірник\w*|дворник\w*"
            r"|клінінг\w*|клининг\w*|мийник\w*|мойщик\w*|автомий\w*|автомой\w*|консьєрж\w*|покоївка\w*|горничн\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "✂️ Сервис и красота",
        re.compile(
            r"\b(?:перукар\w*|парикмахер\w*|барбер\w*|масажист\w*|массажист\w*|манікюр\w*|маникюр\w*"
            r"|косметолог\w*|бровіст\w*|бровист\w*|доглядальн\w*|сиделк\w*|няня|нян[іь]|викладач\w*|вчител\w*|учител\w*|тренер\w*)",
            re.IGNORECASE,
        ),
    ),
)

SOURCE_LABELS: dict[str, str] = {
    "workua": "Work.ua",
    "rabota": "robota.ua",
    "olx": "OLX",
}


def parse_monthly_salary_uah(
    salary_text: str,
    cfg: Settings,
    *,
    title: str = "",
) -> tuple[float, float, float, str]:
    """Разбирает строку зарплаты -> (low_uah, high_uah, mid_uah, kind).

    kind:
      - 'monthly': корректная месячная зарплата (5 000 .. 250 000 грн)
      - 'daily_hourly': почасовая / подённая / < 5 000 грн
      - 'none': зарплата не указана или нераспознана
    """
    raw = (salary_text or "").strip()
    if not raw:
        return 0.0, 0.0, 0.0, "none"

    low_raw = raw.casefold()
    if _NON_MONTHLY_RE.search(raw) or _NON_MONTHLY_RE.search(title or ""):
        # Извлекаем число только для понимания, что ЗП указана (но не мешаем с месячными)
        return 0.0, 0.0, 0.0, "daily_hourly"

    rate = 1.0
    if "$" in low_raw or "usd" in low_raw:
        rate = cfg.usd_rate
    elif "€" in low_raw or "eur" in low_raw:
        rate = cfg.eur_rate

    amounts: list[float] = []
    for m in SALARY_NUM_RE.finditer(raw):
        num_s = re.sub(r"[\s\u00a0\u2007\u202f]", "", m.group(1))
        dec_s = m.group(2)
        suffix = m.group(3)
        try:
            val = float(f"{num_s}.{dec_s}" if dec_s else num_s)
        except ValueError:
            continue
        if suffix:
            val *= 1000.0
        uah = val * rate
        if uah > 0:
            amounts.append(uah)

    if not amounts:
        return 0.0, 0.0, 0.0, "none"

    # Отбрасываем очевидные опечатки вроде лишнего нуля («40 000 - 900 000 грн»)
    clean = [v for v in amounts if MIN_MONTHLY_UAH <= v <= MAX_MONTHLY_UAH]
    if not clean:
        if max(amounts) < MIN_MONTHLY_UAH:
            return 0.0, 0.0, 0.0, "daily_hourly"
        return 0.0, 0.0, 0.0, "none"

    lo = min(clean)
    hi = max(clean)
    mid = (lo + hi) / 2.0
    return lo, hi, mid, "monthly"


def classify_category(vac: Vacancy, *, is_mil: bool | None = None, is_med: bool | None = None) -> str:
    """Присваивает вакансии человекочитаемую категорию/сферу."""
    if is_mil is None:
        is_mil = is_military_vacancy(vac)
    if is_mil:
        return "🪖 Военные / ЗСУ"
    if is_med is None:
        is_med = is_medical_vacancy(vac)
    if is_med:
        return "🏥 Медицина и аптеки"

    title_norm = norm_text(vac.title)
    for name, rx in _CATEGORY_RULES:
        if rx.search(title_norm):
            return name
    full_norm = norm_text(f"{vac.title} {vac.employment}")
    for name, rx in _CATEGORY_RULES:
        if rx.search(full_norm):
            return name
    return "📌 Прочее"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _row_to_vac(r: dict[str, Any]) -> Vacancy:
    key = str(r.get("key") or "")
    vid = key.split(":", 1)[1] if ":" in key else key
    return Vacancy(
        source=str(r.get("source") or ""),
        id=vid,
        title=str(r.get("title") or ""),
        url=str(r.get("url") or ""),
        company=str(r.get("company") or ""),
        city=str(r.get("city") or ""),
        salary=str(r.get("salary") or ""),
        employment=str(r.get("employment") or ""),
        published=str(r.get("published") or ""),
        description=str(r.get("description") or ""),
        remote=bool(r.get("remote")),
    )


def compute_market_analytics(
    rows: list[dict[str, Any]],
    cfg: Settings,
    *,
    exclude_military: bool = False,
    exclude_medical: bool = False,
    source: str = "",
) -> dict[str, Any]:
    """Считает детальную рыночную аналитику по списку вакансий пользователя."""
    src_filter = (source or "").strip().casefold()

    total_raw = len(rows)
    military_total = 0
    medical_total = 0

    filtered: list[dict[str, Any]] = []
    for r in rows:
        if src_filter and str(r.get("source") or "").casefold() != src_filter:
            continue
        vac = _row_to_vac(r)
        is_mil = is_military_vacancy(vac)
        is_med = is_medical_vacancy(vac)
        if is_mil:
            military_total += 1
        if is_med:
            medical_total += 1
        if exclude_military and is_mil:
            continue
        if exclude_medical and is_med:
            continue

        lo, hi, mid, sal_kind = parse_monthly_salary_uah(vac.salary, cfg, title=vac.title)
        cat = classify_category(vac, is_mil=is_mil, is_med=is_med)
        has_resv = bool(_RESERVATION_RE.search(f"{vac.title} {vac.employment} {vac.description}"))
        filtered.append(
            {
                "row": r,
                "vac": vac,
                "category": cat,
                "is_military": is_mil,
                "is_medical": is_med,
                "reservation": has_resv,
                "sal_lo": lo,
                "sal_hi": hi,
                "sal_mid": mid,
                "sal_kind": sal_kind,
            }
        )

    total = len(filtered)
    monthly_vals = sorted(x["sal_mid"] for x in filtered if x["sal_kind"] == "monthly")
    daily_count = sum(1 for x in filtered if x["sal_kind"] == "daily_hourly")
    with_salary = len(monthly_vals) + daily_count
    remote_count = sum(1 for x in filtered if x["vac"].remote)
    reservation_count = sum(1 for x in filtered if x["reservation"])

    summary = {
        "total_raw": total_raw,
        "total": total,
        "with_salary": with_salary,
        "with_salary_pct": round(with_salary * 100.0 / total, 1) if total else 0.0,
        "monthly_count": len(monthly_vals),
        "daily_count": daily_count,
        "avg": round(sum(monthly_vals) / len(monthly_vals)) if monthly_vals else 0,
        "median": round(statistics.median(monthly_vals)) if monthly_vals else 0,
        "p25": round(_percentile(monthly_vals, 0.25)) if monthly_vals else 0,
        "p75": round(_percentile(monthly_vals, 0.75)) if monthly_vals else 0,
        "min": round(monthly_vals[0]) if monthly_vals else 0,
        "max": round(monthly_vals[-1]) if monthly_vals else 0,
        "remote_count": remote_count,
        "reservation_count": reservation_count,
        "military_count": military_total,
        "medical_count": medical_total,
    }

    # 1. Гистограмма зарплат
    buckets: list[dict[str, Any]] = []
    m_total = len(monthly_vals) or 1
    for label, b_lo, b_hi in _SALARY_BUCKETS:
        cnt = sum(1 for v in monthly_vals if b_lo <= v < b_hi)
        buckets.append(
            {
                "label": label,
                "count": cnt,
                "pct": round(cnt * 100.0 / m_total, 1) if monthly_vals else 0.0,
            }
        )

    # 2. Сравнение площадок
    by_source: list[dict[str, Any]] = []
    for src in ALL_SOURCES:
        s_items = [x for x in filtered if x["vac"].source == src]
        s_monthly = sorted(x["sal_mid"] for x in s_items if x["sal_kind"] == "monthly")
        s_with_sal = sum(1 for x in s_items if x["sal_kind"] != "none")
        by_source.append(
            {
                "source": src,
                "name": SOURCE_LABELS.get(src, src),
                "count": len(s_items),
                "with_salary": s_with_sal,
                "with_salary_pct": round(s_with_sal * 100.0 / len(s_items), 1) if s_items else 0.0,
                "monthly_count": len(s_monthly),
                "median": round(statistics.median(s_monthly)) if s_monthly else 0,
                "avg": round(sum(s_monthly) / len(s_monthly)) if s_monthly else 0,
                "max": round(s_monthly[-1]) if s_monthly else 0,
            }
        )

    # 3. Разрез по сферам / профессиям
    cat_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in filtered:
        cat_groups[x["category"]].append(x)

    categories: list[dict[str, Any]] = []
    for cat_name, items in cat_groups.items():
        c_monthly = sorted(x["sal_mid"] for x in items if x["sal_kind"] == "monthly")
        categories.append(
            {
                "name": cat_name,
                "count": len(items),
                "share_pct": round(len(items) * 100.0 / total, 1) if total else 0.0,
                "monthly_count": len(c_monthly),
                "median": round(statistics.median(c_monthly)) if c_monthly else 0,
                "avg": round(sum(c_monthly) / len(c_monthly)) if c_monthly else 0,
                "min": round(c_monthly[0]) if c_monthly else 0,
                "max": round(c_monthly[-1]) if c_monthly else 0,
            }
        )
    categories.sort(key=lambda c: (-c["count"], -c["median"]))

    # 4. Топ-12 самых высокооплачиваемых вакансий
    top_pool = [x for x in filtered if x["sal_kind"] == "monthly"]
    top_pool.sort(key=lambda x: (-x["sal_mid"], -x["sal_hi"]))
    top_vacancies: list[dict[str, Any]] = []
    for x in top_pool[:12]:
        v = x["vac"]
        top_vacancies.append(
            {
                "key": x["row"].get("key", ""),
                "source": v.source,
                "title": v.title,
                "company": v.company,
                "city": v.city,
                "salary": v.salary,
                "salary_mid": round(x["sal_mid"]),
                "category": x["category"],
                "reservation": x["reservation"],
                "published": v.published,
                "url": v.url,
            }
        )

    # 5. Топ работодателей (только с указанной компанией)
    comp_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in filtered:
        comp = x["vac"].company.strip()
        if comp:
            comp_groups[comp].append(x)

    top_companies: list[dict[str, Any]] = []
    for comp, items in comp_groups.items():
        cm = [x["sal_mid"] for x in items if x["sal_kind"] == "monthly"]
        top_companies.append(
            {
                "company": comp,
                "count": len(items),
                "median": round(statistics.median(cm)) if cm else 0,
                "avg": round(sum(cm) / len(cm)) if cm else 0,
            }
        )
    top_companies.sort(key=lambda c: (-c["count"], -c["median"], c["company"]))
    top_companies = top_companies[:10]

    # 6. Активность по часам (когда чаще всего выходят вакансии)
    hour_counter: Counter[int] = Counter()
    for x in filtered:
        fs = str(x["row"].get("first_seen") or "")
        if len(fs) >= 13 and fs[11:13].isdigit():
            hour_counter[int(fs[11:13])] += 1
    by_hour = [{"hour": f"{h:02d}", "count": hour_counter.get(h, 0)} for h in range(24)]

    return {
        "filters": {
            "exclude_military": bool(exclude_military),
            "exclude_medical": bool(exclude_medical),
            "source": src_filter,
        },
        "summary": summary,
        "buckets": buckets,
        "by_source": by_source,
        "categories": categories,
        "top_vacancies": top_vacancies,
        "top_companies": top_companies,
        "by_hour": by_hour,
    }
