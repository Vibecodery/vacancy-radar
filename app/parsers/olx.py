"""Парсер OLX.ua (раздел «Работа», первый listing-grid + created_at:desc)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import re
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from app.core.filters import CITY_ALIASES, canon_city, city_slug_candidates, split_cities
from app.core.models import Vacancy
from app.parsers.base import BaseParser, build_search_terms, clean_node

if TYPE_CHECKING:  # pragma: no cover
    from app.config import Settings
    from app.core.http import Fetcher

log = logging.getLogger("parser.olx")

BASE = "https://www.olx.ua"
MAX_URLS = 15

SALARY_RE = re.compile(
    r"(?:(?:\$|€)\s?\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?"
    r"(?:\s*[–—-]\s*(?:\$|€)?\s?\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?)?)"
    r"|(?:\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?"
    r"(?:\s*[–—-]\s*\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?)?\s*(?:грн\.?|\$|€))",
    re.IGNORECASE,
)
SALARY_PERIOD_RE = re.compile(
    r"^(?:за|в|на)\s+(?:місяць|месяц|годину|час|зміну|смену|день|тиждень|неделю|проєкт|проект)\b",
    re.IGNORECASE,
)
EMPLOYMENT_RE = re.compile(
    r"(?:зайнят\w*|занят\w*|робочий день|рабочий день|графі\w*|графи\w*"
    r"|постійна робота|постоянная работа|сезонна|сезонная|тимчасова|временная"
    r"|підробіт\w*|подработ\w*|стажуван\w*|стажиров\w*"
    r"|віддалена робота|удалённая работа|удаленная работа|дистанційн\w*|вахт\w*"
    r"|позмін\w*|посмен\w*|гнучк\w*|гибк\w*|повний день|полный день)",
    re.IGNORECASE,
)
DATE_LINE_RE = re.compile(
    r"^(?:сьогодні|вчора|сегодня|вчера|\d{1,2}\s+[а-яіїєґ]+\s+\d{4}(?:\s*р\.?|\s*г\.?)?)",
    re.IGNORECASE,
)
REL_TIME_RE = re.compile(
    r"^(сьогодні|вчора|сегодня|вчера)\s+(?:о|в)\s+(\d{1,2}):(\d{2})$",
    re.IGNORECASE,
)


def olx_utc_to_local(
    published: str,
    *,
    now_utc: datetime | None = None,
    local_tz: timezone | None = None,
) -> str:
    """Конвертирует относительное время из SSR HTML OLX (отдаётся в UTC) в локальный часовой пояс."""
    raw = (published or "").strip()
    m = REL_TIME_RE.match(raw)
    if not m:
        return raw
    day_word = m.group(1).casefold()
    hour, minute = int(m.group(2)), int(m.group(3))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return raw

    ref_utc = now_utc or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    tz = local_tz or datetime.now().astimezone().tzinfo or timezone.utc

    base_date = ref_utc.date() - (timedelta(days=1) if day_word in ("вчора", "вчера") else timedelta(0))
    dt_utc = datetime(base_date.year, base_date.month, base_date.day, hour, minute, tzinfo=timezone.utc)
    dt_local = dt_utc.astimezone(tz)
    local_today = ref_utc.astimezone(tz).date()

    hhmm = dt_local.strftime("%H:%M")
    if dt_local.date() == local_today:
        return f"Сьогодні о {hhmm}"
    if dt_local.date() == local_today - timedelta(days=1):
        return f"Вчора о {hhmm}"
    return dt_local.strftime("%d.%m.%Y %H:%M")
REMOTE_MARKERS = ("віддален", "удалён", "удален", "remote", "дистанц")

CITY_SLUGS: dict[str, str] = {
    "киев": "kiev",
    "харьков": "kharkov",
    "одесса": "odessa",
    "днепр": "dnepr",
    "львов": "lvov",
    "винница": "vinnitsa",
    "запорожье": "zaporozhe",
    "ивано-франковск": "ivano-frankovsk",
    "кропивницкий": "kropivnitskiy",
    "николаев": "nikolaev",
    "полтава": "poltava",
    "тернополь": "ternopol",
    "хмельницкий": "khmelnitskiy",
    "черкассы": "cherkassy",
    "чернигов": "chernigov",
    "ужгород": "uzhgorod",
    "сумы": "sumy",
    "житомир": "zhitomir",
    "ровно": "rovno",
    "луцк": "lutsk",
    "черновцы": "chernovtsy",
    "херсон": "kherson",
    "кривой рог": "krivoyrog",
    "белая церковь": "belayatserkov",
    "бровары": "brovary",
    "ирпень": "irpen",
    "буча": "bucha",
    "каменское": "kamenskoe",
    "кременчуг": "kremenchug",
    "мукачево": "mukachevo",
    "борисполь": "borispol",
    "шептицкий": "chervonograd",
    "вишневое": "vishnevoe",
    "павлоград": "pavlograd",
    "краматорск": "kramatorsk",
    "измаил": "izmail",
    "дрогобыч": "drogobych",
    "каменец-подольский": "kamenets-podolskiy",
    "славянск": "slavyansk",
    "вышгород": "vyshgorod",
    "александрия": "aleksandriya",
    "никополь": "nikopol",
    "умань": "uman",
    "конотоп": "konotop",
    "бердичев": "berdichev",
    "ковель": "kovel",
    "коломыя": "kolomyya",
    "смела": "smela",
    "нежин": "nezhin",
    "прилуки": "priluki",
    "стрый": "stryy",
    "калуш": "kalush",
    "фастов": "fastov",
    "обухов": "obukhov",
    "трускавец": "truskavets",
    "коростень": "korosten",
    "шостка": "shostka",
    "лубны": "lubny",
    "миргород": "mirgorod",
    "самар": "novomoskovsk",
    "первомайск": "pervomaysk",
    "вознесенск": "voznesensk",
    "белгород-днестровский": "belgorod-dnestrovskiy",
}

H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)


def _filters_qs(settings: "Settings") -> str:
    parts: list[str] = ["search%5Border%5D=created_at:desc"]
    if settings.no_experience:
        parts.append("search%5Bfilter_enum_experience%5D%5B0%5D=no")
    if settings.no_cv:
        parts.append("search%5Bfilter_enum_mandatory_cv%5D%5B0%5D=optional")

    suitable: list[str] = []
    if settings.disability:
        suitable.append("for_disabled")
    if settings.students:
        suitable.append("for_students")
    for idx, val in enumerate(suitable):
        parts.append(f"search%5Bfilter_enum_suitable%5D%5B{idx}%5D={val}")

    job_types: list[str] = []
    emp_low = {e.casefold().replace("ё", "е") for e in settings.employment if e.strip()}
    if any(m in emp_low for m in ("полная", "повна", "full")):
        job_types.append("perm")
    if any(m in emp_low for m in ("частичная", "часткова", "неполная", "неповна", "part")):
        job_types.append("part_time")
    if any(m in emp_low for m in ("удаленка", "удаленно", "віддалено", "віддалена", "remote")):
        job_types.append("remote")
    for idx, val in enumerate(dict.fromkeys(job_types)):
        parts.append(f"search%5Bfilter_enum_job_type%5D%5B{idx}%5D={val}")

    return "?" + "&".join(parts)


class OlxParser(BaseParser):
    """Парсер OLX.ua (раздел «Работа»)."""

    SOURCE: ClassVar[str] = "olx"
    NAME: ClassVar[str] = "OLX"

    def __init__(self) -> None:
        # canon_city -> найденный слаг или "" (если не найден, чтобы не долбить 404 повторно)
        self._dynamic_slugs: dict[str, str] = {}

    def _lookup_slug(self, name: str) -> str | None:
        c = canon_city(name)
        if c in CITY_SLUGS:
            return CITY_SLUGS[c]
        found = self._dynamic_slugs.get(c)
        return found if found else None

    async def _resolve_unknown_slugs(self, fetcher: "Fetcher", names: list[str]) -> None:
        """Для редких городов один раз подбирает рабочий слаг OLX по транслитерации и кеширует его."""
        for raw_name in names:
            c = canon_city(raw_name)
            if not c or c in CITY_SLUGS or c in self._dynamic_slugs:
                continue
            forms = [raw_name, c] + [k for k, v in CITY_ALIASES.items() if v == c][:4]
            candidates: list[str] = []
            for form in forms:
                for cand in city_slug_candidates(form):
                    if cand not in candidates:
                        candidates.append(cand)
            resolved = ""
            for cand in candidates[:4]:
                try:
                    html = await fetcher.get(f"{BASE}/uk/rabota/{cand}/", referer=f"{BASE}/uk/rabota/")
                except Exception:
                    continue
                m = H1_RE.search(html)
                h1 = re.sub(r"<[^>]+>|\s+", " ", m.group(1)).strip().casefold() if m else ""
                if h1 and "робота" in h1 and "україн" not in h1 and h1 != "робота":
                    resolved = cand
                    log.info("OLX: определён слаг города %r -> %s (%s)", raw_name, cand, h1)
                    break
            self._dynamic_slugs[c] = resolved

    async def parse(self, fetcher: "Fetcher", settings: "Settings") -> list[Vacancy]:
        names, _, _ = split_cities(settings)
        await self._resolve_unknown_slugs(fetcher, names)
        category_id = settings.olx_category_id
        site_filters_on = (
            settings.no_experience
            or settings.disability
            or settings.no_cv
            or settings.students
            or bool(settings.employment)
        )

        if category_id and not site_filters_on:
            try:
                api_vacs = await self._api_search(fetcher, settings, category_id)
                if api_vacs:
                    return api_vacs
            except Exception as exc:
                log.warning("OLX API (category_id=%s) провалился: %s", category_id, exc)

        urls = self._urls(settings)
        seen: set[str] = set()
        base: dict[str, Vacancy] = {}
        errors: list[Exception] = []

        for url in urls:
            try:
                html = await fetcher.get(url, referer=f"{BASE}/uk/rabota/")
            except Exception as exc:
                log.warning("OLX не отдал %s: %s", url, exc)
                errors.append(exc)
                continue
            for vac in self._extract_html(html):
                if vac.id not in seen:
                    seen.add(vac.id)
                    base[vac.id] = vac

        if errors and len(errors) == len(urls):
            raise errors[0]
        return list(base.values())

    def _urls(self, settings: "Settings") -> list[str]:
        names, want_remote, want_all = split_cities(settings)
        slugs = list(dict.fromkeys(s for s in (self._lookup_slug(n) for n in names) if s))
        has_unknown = any(self._lookup_slug(n) is None for n in names)
        search_terms = build_search_terms(settings)
        qs = _filters_qs(settings)

        urls: list[str] = []
        for slug in slugs:
            for kw in search_terms:
                tail = f"q-{quote_plus(kw)}/" if kw else ""
                urls.append(f"{BASE}/uk/rabota/{slug}/{tail}{qs}")
        if has_unknown or want_all or want_remote or not slugs:
            for kw in search_terms:
                tail = f"q-{quote_plus(kw)}/" if kw else ""
                urls.append(f"{BASE}/uk/rabota/{tail}{qs}")

        return list(dict.fromkeys(urls))[:MAX_URLS]

    async def _api_search(self, fetcher: "Fetcher", settings: "Settings", category_id: str) -> list[Vacancy]:
        seen: set[str] = set()
        out: list[Vacancy] = []
        for kw in build_search_terms(settings):
            url = f"{BASE}/api/v1/offers/?category_id={category_id}&limit=40&sort_by=created_at:desc"
            if kw:
                url += f"&query={quote_plus(kw)}"
            data = await fetcher.get_json(url, referer=f"{BASE}/uk/rabota/")
            for item in data.get("data") or []:
                vac = self._map_api(item)
                if vac.id and vac.id not in seen:
                    seen.add(vac.id)
                    out.append(vac)
        return out

    def _map_api(self, item: dict) -> Vacancy:
        vid = str(item.get("id") or "")
        location = item.get("location") or {}
        city = str(((location.get("city") or {}).get("name")) or "")
        params = item.get("params") or []
        salary = ""
        employment_parts: list[str] = []
        for param in params:
            value = param.get("value") or {}
            label = str(value.get("label") or "")
            key = str(param.get("key") or "")
            if key == "price" and label and SALARY_RE.search(label):
                salary = label
            elif label and EMPLOYMENT_RE.search(label):
                employment_parts.append(label)
        title = str(item.get("title") or "")
        desc = str(item.get("description") or "")
        raw_created = str(item.get("created_at") or "").strip()
        published = raw_created.replace("T", " ")[:16]
        if raw_created:
            try:
                dt = datetime.fromisoformat(raw_created.replace("Z", "+00:00"))
                if dt.tzinfo is not None:
                    published = dt.astimezone().strftime("%Y-%m-%d %H:%M")
            except ValueError:
                pass
        employment = " · ".join(dict.fromkeys(employment_parts))
        remote = any(mark in f"{title} {desc} {employment}".casefold() for mark in REMOTE_MARKERS)
        return Vacancy(
            source=self.SOURCE,
            id=vid,
            title=title,
            url=str(item.get("url") or f"{BASE}/uk/rabota/"),
            company=str(((item.get("user") or {}).get("company_name")) or ""),
            city=city,
            salary=salary,
            employment=employment,
            published=published,
            description=desc,
            remote=remote,
        )

    @staticmethod
    def _extract_company(card) -> str:
        for link in card.select('a[href*=".olx.ua"]'):
            href = (link.get("href") or "").casefold()
            if "/obyavlenie/" in href:
                continue
            txt = clean_node(link)
            if txt:
                return txt
        return ""

    @staticmethod
    def _parse_card_paragraphs(texts: list[str], company: str) -> tuple[str, str, str, str, str]:
        salary = ""
        published = ""
        employment_parts: list[str] = []
        pre_salary_texts: list[str] = []
        post_salary_texts: list[str] = []
        seen_salary = False

        i = 0
        while i < len(texts):
            t = texts[i]
            if company and t == company:
                i += 1
                continue
            if not salary and SALARY_RE.search(t):
                salary = t
                seen_salary = True
                if i + 1 < len(texts) and SALARY_PERIOD_RE.match(texts[i + 1]):
                    salary = f"{salary} {texts[i + 1]}"
                    i += 2
                    continue
                i += 1
                continue
            if SALARY_PERIOD_RE.match(t):
                i += 1
                continue
            if DATE_LINE_RE.match(t):
                published = t
                i += 1
                continue
            if EMPLOYMENT_RE.search(t):
                employment_parts.append(t)
                i += 1
                continue

            dash_parts = re.split(r"\s+[–—-]\s+", t, maxsplit=1)
            if len(dash_parts) == 2 and DATE_LINE_RE.match(dash_parts[1].strip()):
                (post_salary_texts if seen_salary else pre_salary_texts).append(dash_parts[0].strip())
                if not published:
                    published = dash_parts[1].strip()
                i += 1
                continue

            (post_salary_texts if seen_salary else pre_salary_texts).append(t)
            i += 1

        # На OLX город всегда идёт ПОСЛЕ компании и зарплаты, а компания без ссылки
        # (*.olx.ua) попадает в первый абзац ДО зарплаты/города.
        city_candidates = post_salary_texts or pre_salary_texts
        if not company:
            if post_salary_texts and pre_salary_texts:
                company = pre_salary_texts[0]
            elif len(pre_salary_texts) >= 2:
                company = pre_salary_texts[0]
                city_candidates = pre_salary_texts[1:]

        city = ""
        for cand in reversed(city_candidates):
            head = re.sub(r"\s+,", ",", cand).split(",")[0].strip(" ,")
            if not head or len(head) > 40 or DATE_LINE_RE.match(head):
                continue
            if re.search(r"[A-Za-zА-Яа-яІіЇїЄєҐґ]", head):
                city = head
                break

        employment = " · ".join(dict.fromkeys(employment_parts))
        return company, salary, employment, city, olx_utc_to_local(published)

    def _extract_html(self, html: str) -> list[Vacancy]:
        soup = BeautifulSoup(html, "lxml")
        grid = soup.select_one('[data-testid="listing-grid"]')
        if grid is None:
            return []
        cards = grid.select('div[data-cy="l-card"]')

        out: list[Vacancy] = []
        for card in cards:
            vid = (card.get("id") or "").strip()
            link = card.select_one('a[data-testid="card-title-link"]') or card.select_one("a[href*='/obyavlenie/']")
            if not vid or link is None:
                continue
            raw_href = (link.get("href") or "").strip()
            # Пропускаем платные ротируемые «ТОП»-объявления (search_reason=search|promoted):
            # OLX случайно подмешивает в них старые объявления (недельной-месячной давности)
            # при каждом обновлении страницы, из-за чего бот принимал их за «новые».
            if "promoted" in raw_href.casefold() or card.select_one('[data-testid="adCard-featured"]'):
                continue
            href = raw_href.split("?")[0]
            path = href if href.startswith(("http", "/")) else "/" + href
            if "/obyavlenie/rabota/" not in path:
                continue

            title = clean_node(link)
            if not title:
                h4 = card.select_one("h4") or card.select_one("h6")
                title = clean_node(h4)

            company = self._extract_company(card)
            texts = [t for t in (clean_node(p) for p in card.find_all("p")) if t]
            company, salary, employment, city, published = self._parse_card_paragraphs(texts, company)
            remote = any(
                mark in f"{employment} {city} {title}".casefold() for mark in REMOTE_MARKERS
            )

            out.append(
                Vacancy(
                    source=self.SOURCE,
                    id=vid,
                    title=title,
                    url=urljoin(BASE, href),
                    company=company,
                    city=city,
                    salary=salary,
                    employment=employment,
                    published=published,
                    remote=remote,
                )
            )
        return out
