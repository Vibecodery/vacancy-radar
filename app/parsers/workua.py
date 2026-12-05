"""Парсер Work.ua (HTML-выдача со слаговыми URL и сайтовыми фильтрами)."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from app.core.filters import canon_city, register_city_alias, split_cities
from app.core.models import Vacancy
from app.parsers.base import BaseParser, build_search_terms, clean_node

if TYPE_CHECKING:  # pragma: no cover
    from app.config import Settings
    from app.core.http import Fetcher

log = logging.getLogger("parser.workua")

BASE = "https://www.work.ua"
MAX_URLS = 15

CITY_SLUGS: dict[str, str] = {
    "киев": "kyiv",
    "харьков": "kharkiv",
    "одесса": "odesa",
    "днепр": "dnipro",
    "львов": "lviv",
    "винница": "vinnytsia",
    "запорожье": "zaporizhzhia",
    "полтава": "poltava",
    "николаев": "mykolaiv",
    "чернигов": "chernihiv",
    "черкассы": "cherkasy",
    "ивано-франковск": "ivano-frankivsk",
    "тернополь": "ternopil",
    "ужгород": "uzhhorod",
    "хмельницкий": "khmelnytskyi",
    "кропивницкий": "kropyvnytskyi",
    "сумы": "sumy",
    "житомир": "zhytomyr",
    "ровно": "rivne",
    "луцк": "lutsk",
    "черновцы": "chernivtsi",
    "херсон": "kherson",
    "бровары": "brovary",
    "ирпень": "irpin",
    "буча": "bucha",
    "борисполь": "boryspil",
    "павлоград": "pavlohrad",
    "краматорск": "kramatorsk",
    "измаил": "izmail",
    "дрогобыч": "drohobych",
    "славянск": "sloviansk",
    "вышгород": "vyshhorod",
    "никополь": "nikopol",
    "умань": "uman",
    "конотоп": "konotop",
    "бердичев": "berdychiv",
    "ковель": "kovel",
    "коломыя": "kolomyia",
    "смела": "smila",
    "нежин": "nizhyn",
    "прилуки": "pryluky",
    "стрый": "stryi",
    "калуш": "kalush",
    "фастов": "fastiv",
    "обухов": "obukhiv",
    "трускавец": "truskavets",
    "коростень": "korosten",
    "шостка": "shostka",
    "лубны": "lubny",
    "миргород": "myrhorod",
    "вознесенск": "voznesensk",
    "белгород-днестровский": "bilhorod-dnistrovskyi",
}

# Для составных/переименованных/одноимённых городов Work.ua гарантированно работает через ?region=ID
REGION_IDS: dict[str, int] = {
    "кривой рог": 134,
    "белая церковь": 250,
    "каменец-подольский": 581,
    "мукачево": 519,
    "шептицкий": 385,
    "подольск": 421,
    "каменское": 131,
    "кременчуг": 446,
    "самар": 140,
    "черноморск": 417,
    "вишневое": 673,
    "александрия": 290,
    "первомайск": 404,
}

TYPEAHEAD_SCRIPT_RE = re.compile(r"(?:https?:)?(//st\.work\.ua/js/typeahead-cities-min[^\"'\s]+\.js)", re.IGNORECASE)
TYPEAHEAD_CITY_RE = re.compile(
    r'\{[^{}]*?id:"(\d+)"[^{}]*?ua:"([^"]+)"[^{}]*?ru:"([^"]+)"[^{}]*?en:"([^"]+)"[^{}]*?\}',
)

VACANCY_ID_RE = re.compile(r"/jobs/(\d+)/?")
DATE_FROM_TITLE_RE = re.compile(r"від\s+([0-9]{1,2}\s+[а-щьюяіїєґ'’\s]+\d{4})\s*$", re.IGNORECASE)
SALARY_RE = re.compile(
    r"(?:(?:\$|€)\s?\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?"
    r"(?:\s*[–—-]\s*(?:\$|€)?\s?\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?)?)"
    r"|(?:\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?"
    r"(?:\s*[–—-]\s*\d[\d\s\u00a0\u2007\u202f]{0,11}(?:[.,]\d{1,2})?)?\s*(?:грн|\$|€))",
    re.IGNORECASE,
)
COMPANY_NOISE_RE = re.compile(r"(?:\s*,\s*Агенція|\s+VIP)+\s*$", re.IGNORECASE)
AGENCY_MARKER_RE = re.compile(r"(?:,\s*агенція\b|\bагенція\b|\bрекрутингов\w*\s+аген)", re.IGNORECASE)
REMOTE_MARKERS = ("дистанц", "віддален", "удалён", "удален", "remote")


def _filters_qs(
    settings: "Settings",
    *,
    region_id: int | None = None,
    search_kw: str = "",
) -> str:
    parts: list[str] = []
    if region_id is not None:
        parts.append(f"region={region_id}")
    if search_kw:
        parts.append(f"search={quote(search_kw, safe='')}")
    if settings.no_experience:
        parts.append("experience=1")
    if settings.disability:
        parts.append("disability=1")
    if settings.no_cv:
        parts.append("noresume=1")
    if settings.students:
        parts.append("student=1")
    if settings.reservation:
        parts.append("deferment=1")
    if settings.has_phone:
        parts.append("has_phone=1")

    emp_low = {e.casefold().replace("ё", "е") for e in settings.employment if e.strip()}
    want_full = any(m in emp_low for m in ("полная", "повна", "full"))
    want_part = any(m in emp_low for m in ("частичная", "часткова", "неполная", "неповна", "part"))
    want_hybrid = any(m in emp_low for m in ("гибрид", "гібрид", "hybrid"))
    if want_full and not want_part:
        parts.append("employment=74")
    elif want_part and not want_full:
        parts.append("employment=75")
    if want_hybrid:
        parts.append("hybrid=1")

    return "?" + "&".join(parts) if parts else ""


class WorkUaParser(BaseParser):
    """Парсер карточек Work.ua."""

    SOURCE: ClassVar[str] = "workua"
    NAME: ClassVar[str] = "Work.ua"

    def __init__(self) -> None:
        self._dynamic_regions: dict[str, int] = {}
        self._dynamic_loaded: bool = False

    async def _ensure_dynamic_regions(self, fetcher: "Fetcher", names: list[str]) -> None:
        """Подгружает официальный справочник 1500+ городов Work.ua при запросе редкого города."""
        if self._dynamic_loaded:
            return
        need_lookup = any(
            canon_city(n) not in CITY_SLUGS and canon_city(n) not in REGION_IDS
            for n in names
        )
        if not need_lookup:
            return
        self._dynamic_loaded = True
        try:
            page = await fetcher.get(f"{BASE}/jobs/", referer=BASE + "/")
            m = TYPEAHEAD_SCRIPT_RE.search(page)
            if not m:
                return
            js = await fetcher.get("https:" + m.group(1), referer=f"{BASE}/jobs/")
            for cid_s, ua, ru, en in TYPEAHEAD_CITY_RE.findall(js):
                cid = int(cid_s)
                ua_base = ua.split("(")[0].strip()
                ru_base = ru.split("(")[0].strip()
                en_base = en.split("(")[0].strip()
                canonical = canon_city(ru_base or ua_base)
                for variant in (ua, ru, en, ua_base, ru_base, en_base):
                    key = canon_city(variant)
                    if key and key not in self._dynamic_regions:
                        self._dynamic_regions[key] = cid
                if canonical:
                    for variant in (ua_base, ru_base, en_base):
                        register_city_alias(variant, canonical)
            log.info("Work.ua: загружен справочник городов (%d записей)", len(self._dynamic_regions))
        except Exception as exc:
            log.warning("Work.ua: не удалось загрузить справочник малых городов: %s", exc)

    async def parse(self, fetcher: "Fetcher", settings: "Settings") -> list[Vacancy]:
        names, _, _ = split_cities(settings)
        await self._ensure_dynamic_regions(fetcher, names)
        targets = self._urls(settings)
        result: list[Vacancy] = []
        seen: set[str] = set()
        errors: list[Exception] = []

        for url, force_remote in targets:
            try:
                html = await fetcher.get(url, referer=BASE + "/")
            except Exception as exc:
                log.warning("Work.ua не отдал %s: %s", url, exc)
                errors.append(exc)
                continue
            for vac in self._extract(html, force_remote=force_remote, skip_agencies=settings.no_agencies):
                if vac.id not in seen:
                    seen.add(vac.id)
                    result.append(vac)

        if errors and len(errors) == len(targets):
            raise errors[0]
        return result

    def _urls(self, settings: "Settings") -> list[tuple[str, bool]]:
        names, want_remote, want_all = split_cities(settings)
        slugs: list[str] = []
        region_ids: list[int] = []
        has_unknown = False
        for n in names:
            c = canon_city(n)
            if c in CITY_SLUGS:
                if CITY_SLUGS[c] not in slugs:
                    slugs.append(CITY_SLUGS[c])
            elif c in REGION_IDS:
                if REGION_IDS[c] not in region_ids:
                    region_ids.append(REGION_IDS[c])
            elif c in self._dynamic_regions:
                rid = self._dynamic_regions[c]
                if rid not in region_ids:
                    region_ids.append(rid)
            else:
                has_unknown = True

        search_terms = build_search_terms(settings)
        qs = _filters_qs(settings)

        urls: list[tuple[str, bool]] = []
        need_all_ua = has_unknown or want_all or (not slugs and not region_ids and not want_remote)

        for kw in search_terms:
            slug_kw = quote(re.sub(r"\s+", "+", kw), safe="+")
            tail = f"-{slug_kw}" if slug_kw else ""
            for slug in slugs:
                urls.append((f"{BASE}/jobs-{slug}{tail}/{qs}", False))
            for rid in region_ids:
                r_qs = _filters_qs(settings, region_id=rid, search_kw=kw)
                urls.append((f"{BASE}/jobs/{r_qs}", False))
            if need_all_ua:
                if tail:
                    urls.append((f"{BASE}/jobs{tail}/{qs}", False))
                else:
                    urls.append((f"{BASE}/jobs-ukraine/{qs}", False))
            if want_remote:
                urls.append((f"{BASE}/jobs-remote{tail}/{qs}", True))

        return list(dict.fromkeys(urls))[:MAX_URLS]

    def _extract(self, html: str, *, force_remote: bool = False, skip_agencies: bool = False) -> list[Vacancy]:
        soup = BeautifulSoup(html, "lxml")
        container = soup.select_one("div#pjax-job-list") or soup
        cards = [c for c in container.select("div.card") if c.select_one("a[href*='/jobs/']")]

        out: list[Vacancy] = []
        for card in cards:
            link = card.select_one("h2 a[href*='/jobs/']") or card.select_one("a[href*='/jobs/']")
            if link is None:
                continue
            href = (link.get("href") or "").split("?")[0]
            match = VACANCY_ID_RE.search(href)
            if not match:
                continue

            title = clean_node(link)
            published = clean_node(card.find("time"))
            if not published:
                title_attr = str(link.get("title") or "").strip()
                date_match = DATE_FROM_TITLE_RE.search(title_attr)
                if date_match:
                    published = date_match.group(1).strip()

            salary = ""
            company = ""
            city = ""
            is_agency = False
            has_chat = False
            employment_parts: list[str] = []
            for row in card.select("div.text-indent"):
                icon = row.find("span", class_="glyphicon")
                icon_cls = " ".join(attr for attr in (icon.get("class") or []) if attr != "glyphicon") if icon else ""
                text = re.sub(r"\s+", " ", row.get_text(" ", strip=True))
                if "glyphicon-hryvnia" in icon_cls:
                    salary_match = SALARY_RE.search(text)
                    salary = salary_match.group(0).strip() if salary_match else text[:80]
                elif "glyphicon-company" in icon_cls:
                    if AGENCY_MARKER_RE.search(text):
                        is_agency = True
                    strong = row.select_one("span.strong-600")
                    company = clean_node(strong) if strong else COMPANY_NOISE_RE.sub("", text).strip()
                elif "glyphicon-map-marker" in icon_cls:
                    city = text
                elif "glyphicon-list" in icon_cls and len(employment_parts) < 3:
                    employment_parts.append(text)
                elif "glyphicon-messenger-connect" in icon_cls:
                    has_chat = True

            if skip_agencies and is_agency:
                continue
            if has_chat:
                employment_parts.append("💬 Чат")

            description = clean_node(card.select_one("p.ellipsis"))
            employment_text = " ".join(employment_parts)
            remote = force_remote or any(
                tok in f"{city} {employment_text} {title}".casefold() for tok in REMOTE_MARKERS
            )

            out.append(
                Vacancy(
                    source=self.SOURCE,
                    id=match.group(1),
                    title=title,
                    url=urljoin(BASE, href),
                    company=company,
                    city=city,
                    salary=salary,
                    employment=" · ".join(employment_parts),
                    published=published,
                    description=description,
                    remote=remote,
                )
            )
        return out
