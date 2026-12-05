"""Парсер robota.ua (GraphQL BY_DATE + REST fallback api.rabota.ua)."""

from __future__ import annotations

from datetime import datetime
import logging
import re
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urlencode

from app.core.filters import canon_city, register_city_alias, split_cities
from app.core.http import SiteError
from app.core.models import Vacancy
from app.parsers.base import BaseParser, build_search_terms

if TYPE_CHECKING:  # pragma: no cover
    from app.config import Settings
    from app.core.http import Fetcher

log = logging.getLogger("parser.rabota")

API = "https://api.rabota.ua/vacancy/search"
SITE = "https://robota.ua"
PER_PAGE = 40
MAX_QUERIES = 16

GQL_API = "https://dracula.robota.ua/?q=getPublishedVacanciesList"
GQL_SORT = "BY_DATE"
GQL_QUERY = """
query getPublishedVacanciesList($filter: PublishedVacanciesFilterInput!, $pagination: PublishedVacanciesPaginationInput!, $sort: PublishedVacanciesSortType!) {
  publishedVacancies(filter: $filter, pagination: $pagination, sort: $sort) {
    totalCount
    items {
      id
      title
      description
      sortDate
      sortDateText
      salary { amount comment amountFrom amountTo }
      company { id name }
      city { id name }
      badges { name }
    }
  }
}
"""

CITY_DICT_API = "https://api.rabota.ua/dictionary/city"

CITY_IDS: dict[str, int] = {
    "киев": 1,
    "львов": 2,
    "одесса": 3,
    "днепр": 4,
    "винница": 5,
    "житомир": 7,
    "запорожье": 9,
    "ивано-франковск": 10,
    "кропивницкий": 11,
    "луцк": 14,
    "николаев": 15,
    "никополь": 16,
    "полтава": 17,
    "ровно": 18,
    "сумы": 19,
    "тернополь": 20,
    "харьков": 21,
    "херсон": 22,
    "хмельницкий": 23,
    "черкассы": 24,
    "чернигов": 25,
    "черновцы": 26,
    "ужгород": 28,
    "кривой рог": 31,
    "кременчуг": 35,
    "ковель": 67,
    "каменское": 82,
    "самар": 88,
    "павлоград": 90,
    "краматорск": 121,
    "славянск": 131,
    "бердичев": 143,
    "коростень": 148,
    "мукачево": 170,
    "калуш": 204,
    "коломыя": 205,
    "белая церковь": 215,
    "борисполь": 218,
    "бровары": 221,
    "буча": 222,
    "вышгород": 226,
    "ирпень": 229,
    "обухов": 234,
    "фастов": 244,
    "александрия": 246,
    "дрогобыч": 298,
    "стрый": 312,
    "трускавец": 313,
    "шептицкий": 315,
    "вознесенск": 323,
    "первомайск": 332,
    "белгород-днестровский": 338,
    "измаил": 344,
    "черноморск": 345,
    "подольск": 349,
    "лубны": 376,
    "миргород": 378,
    "конотоп": 409,
    "шостка": 419,
    "каменец-подольский": 485,
    "смела": 510,
    "умань": 512,
    "нежин": 528,
    "прилуки": 531,
    "вишневое": 571,
}

REMOTE_HINTS = ("удалён", "удален", "видален", "віддален", "дистанц", "remote")


def _fmt_number(value: int | float | str) -> str:
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(value)


def format_salary(low: int, high: int, amount: int, comment: str) -> str:
    """Объединяет числовую вилку и комментарий, не теряя сумму."""
    num_part = ""
    if low and high and low != high:
        num_part = f"{_fmt_number(low)} – {_fmt_number(high)} грн"
    elif low:
        num_part = f"{_fmt_number(low)} грн"
    elif high:
        num_part = f"{_fmt_number(high)} грн"
    elif amount:
        num_part = f"{_fmt_number(amount)} грн"

    clean_comment = re.sub(r"\s+", " ", (comment or "")).strip()
    if num_part and clean_comment:
        digits_low = str(low or amount or high)
        if digits_low and digits_low in re.sub(r"\s+", "", clean_comment):
            return clean_comment
        return f"{num_part} ({clean_comment})"
    return num_part or clean_comment


class RabotaParser(BaseParser):
    """Парсер robota.ua через GraphQL с автоматическим REST fallback."""

    SOURCE: ClassVar[str] = "rabota"
    NAME: ClassVar[str] = "robota.ua"

    def __init__(self) -> None:
        self._dynamic_city_ids: dict[str, int] = {}
        self._dynamic_loaded: bool = False

    async def _ensure_dynamic_cities(self, fetcher: "Fetcher", names: list[str]) -> None:
        """Подгружает официальный справочник 3700+ городов robota.ua при запросе редкого города."""
        if self._dynamic_loaded:
            return
        if not any(canon_city(n) not in CITY_IDS for n in names):
            return
        self._dynamic_loaded = True
        try:
            items = await fetcher.get_json(CITY_DICT_API, referer=f"{SITE}/")
            if not isinstance(items, list):
                return
            ua_items = [
                c for c in items
                if isinstance(c, dict)
                and (c.get("regionName") or {}).get("ua") != "Інші країни"
                and c.get("id") not in (0, 34, None)
            ]
            # Крупнейший одноимённый населённый пункт идёт первым
            ua_items.sort(key=lambda x: int(x.get("vacancyCount") or 0), reverse=True)
            for item in ua_items:
                cid = int(item["id"])
                ru = str(item.get("ru") or "").strip()
                ua = str(item.get("ua") or "").strip()
                en = str(item.get("en") or "").strip()
                ru_base = ru.split(",")[0].strip()
                ua_base = ua.split(",")[0].strip()
                en_base = en.split(",")[0].strip()
                canonical = canon_city(ru_base or ua_base)
                for variant in (ru, ua, en, ru_base, ua_base, en_base):
                    key = canon_city(variant)
                    if key and key not in self._dynamic_city_ids:
                        self._dynamic_city_ids[key] = cid
                if canonical:
                    for variant in (ru_base, ua_base, en_base):
                        register_city_alias(variant, canonical)
            log.info("robota.ua: загружен справочник городов (%d записей)", len(self._dynamic_city_ids))
        except Exception as exc:
            log.warning("robota.ua: не удалось загрузить справочник малых городов: %s", exc)

    def _lookup_city_id(self, name: str) -> int | None:
        c = canon_city(name)
        return CITY_IDS.get(c) or self._dynamic_city_ids.get(c)

    async def parse(self, fetcher: "Fetcher", settings: "Settings") -> list[Vacancy]:
        names, _, _ = split_cities(settings)
        await self._ensure_dynamic_cities(fetcher, names)
        plan = self._build_queries(settings)
        found: dict[str, Vacancy] = {}
        errors: list[Exception] = []
        site_filters_on = (
            settings.no_experience
            or settings.disability
            or settings.no_cv
            or settings.reservation
            or settings.no_agencies
            or (settings.strict_salary and settings.salary_min > 0)
        )

        for query, city_id, is_remote in plan:
            try:
                batch = await self._search_gql(fetcher, query, city_id, is_remote, settings)
            except Exception as gql_exc:
                if site_filters_on:
                    log.warning("robota GraphQL ошибка (%s, city=%s, remote=%s): %s", query, city_id, is_remote, gql_exc)
                    errors.append(gql_exc)
                    continue
                log.warning("robota GraphQL недоступен (%s), пробую REST fallback", gql_exc)
                try:
                    batch = await self._search_rest(fetcher, query, city_id, is_remote)
                except Exception as rest_exc:
                    log.warning("robota REST fallback тоже упал: %s", rest_exc)
                    errors.append(rest_exc)
                    continue

            for vid, vac in batch.items():
                if vid not in found:
                    found[vid] = vac
                elif vac.remote and not found[vid].remote:
                    found[vid].remote = True

        if errors and len(errors) == len(plan):
            raise errors[0]
        return list(found.values())

    def _build_queries(self, settings: "Settings") -> list[tuple[str, int | None, bool]]:
        search_terms = build_search_terms(settings)
        names, want_remote, want_all = split_cities(settings)
        if not want_remote:
            want_remote = any(
                any(hint in e.casefold() for hint in REMOTE_HINTS) for e in settings.employment
            )

        city_ids = list(dict.fromkeys(cid for cid in (self._lookup_city_id(n) for n in names) if cid is not None))
        has_unknown = any(self._lookup_city_id(n) is None for n in names)
        need_all_ua = has_unknown or want_all or (not city_ids and not want_remote)

        geo_targets: list[tuple[int | None, bool]] = [(cid, False) for cid in city_ids]
        if need_all_ua:
            geo_targets.append((None, False))
        if want_remote:
            geo_targets.append((None, True))

        plan = [(term, cid, is_remote) for term in search_terms for cid, is_remote in geo_targets]
        return list(dict.fromkeys(plan))[:MAX_QUERIES]

    async def _search_gql(
        self,
        fetcher: "Fetcher",
        query: str,
        city_id: int | None,
        is_remote: bool,
        settings: "Settings",
    ) -> dict[str, Vacancy]:
        schedule_ids = [3] if is_remote else []
        payload = {
            "operationName": "getPublishedVacanciesList",
            "variables": {
                "pagination": {"count": PER_PAGE, "page": 0},
                "filter": self._gql_filter(query, city_id, schedule_ids, settings),
                "sort": GQL_SORT,
                "isBrowser": True,
            },
            "query": GQL_QUERY,
        }
        data = await fetcher.post_json(
            GQL_API,
            payload,
            referer=f"{SITE}/",
            headers={"Accept-Language": "uk", "Origin": SITE},
        )
        node = (data.get("data") or {}).get("publishedVacancies")
        if node is None and data.get("errors"):
            raise SiteError(f"robota GraphQL errors: {str(data['errors'])[:160]}")

        found: dict[str, Vacancy] = {}
        for item in (node or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            vac = self._vacancy_gql(item, force_remote=is_remote)
            if vac.id and vac.id not in found:
                found[vac.id] = vac
        return found

    @staticmethod
    def _gql_filter(query: str, city_id: int | None, schedule_ids: list[int], settings: "Settings") -> dict:
        filt: dict = {
            "keywords": query or "",
            "additionalKeywords": "",
            "clusterKeywords": [],
            "militaryVacancyDisplayMode": "EXCLUDED" if settings.no_military else "APPENDED",
            "metroBranches": [],
            "location": {"longitude": 0, "latitude": 0},
            "salary": 0,
            "districtIds": [],
            "microDistrictIds": [],
            "scheduleIds": schedule_ids,
            "rubrics": [],
            "showAgencies": not settings.no_agencies,
            "showOnlyNoCvApplyVacancies": settings.no_cv,
            "showOnlySpecialNeeds": settings.disability,
            "showOnlyWithoutExperience": settings.no_experience,
            "showOnlyNotViewed": False,
            "showWithoutSalary": not (settings.strict_salary and settings.salary_min > 0),
            "isReservation": settings.reservation,
            "isForVeterans": False,
            "isOfficeWithGenerator": False,
            "isOfficeWithShelter": False,
            "gender": None,
            "branchIds": [],
        }
        if city_id is not None:
            filt["cityId"] = city_id
        return filt

    def _vacancy_gql(self, item: dict, *, force_remote: bool = False) -> Vacancy:
        vid = str(item.get("id") or "")
        company = item.get("company") or {}
        notebook_id = str(company.get("id") or "")
        url = f"{SITE}/company{notebook_id}/vacancy{vid}" if notebook_id else f"{SITE}/vacancy/{vid}"

        city = str((item.get("city") or {}).get("name") or "")
        title = str(item.get("title") or "")
        desc = re.sub(r"\s+", " ", str(item.get("description") or "")).strip()
        badges = [str(b.get("name") or "") for b in item.get("badges") or [] if isinstance(b, dict)]
        remote = (
            force_remote
            or city.casefold() in ("другие страны", "інші країни")
            or any(hint in f"{title} {desc} {city}".casefold() for hint in REMOTE_HINTS)
        )

        sal = item.get("salary") or {}
        salary = format_salary(
            sal.get("amountFrom") or 0,
            sal.get("amountTo") or 0,
            sal.get("amount") or 0,
            str(sal.get("comment") or ""),
        )

        return Vacancy(
            source=self.SOURCE,
            id=vid,
            title=title,
            url=url,
            company=str(company.get("name") or ""),
            city=city,
            salary=salary,
            employment=" · ".join(x for x in badges if x),
            published=self._published_gql(item),
            description=desc,
            remote=remote,
        )

    @staticmethod
    def _published_gql(item: dict) -> str:
        text = str(item.get("sortDateText") or "").strip()
        if text:
            return text
        raw_date = str(item.get("sortDate") or "")
        if not raw_date:
            return ""
        try:
            dt = datetime.fromisoformat(raw_date.replace("Z", "").split(".")[0])
            return dt.strftime("%d.%m %H:%M")
        except ValueError:
            return raw_date[:16]

    async def _search_rest(
        self, fetcher: "Fetcher", query: str, city_id: int | None, is_remote: bool
    ) -> dict[str, Vacancy]:
        params: dict[str, str] = {"count": str(PER_PAGE), "page": "0"}
        if query:
            params["keyWords"] = query
        if city_id is not None:
            params["cityId"] = str(city_id)
        if is_remote:
            params["scheduleId"] = "3"

        url = f"{API}?{urlencode(params)}"
        data = await fetcher.get_json(url, referer=f"{SITE}/")
        found: dict[str, Vacancy] = {}
        for doc in data.get("documents") or []:
            if not isinstance(doc, dict):
                continue
            vac = self._vacancy_rest(doc, force_remote=is_remote)
            if vac.id and vac.id not in found:
                found[vac.id] = vac
        return found

    def _vacancy_rest(self, doc: dict, *, force_remote: bool = False) -> Vacancy:
        vid = str(doc.get("id") or "")
        notebook_id = str(doc.get("notebookId") or "")
        url = f"{SITE}/company{notebook_id}/vacancy{vid}" if notebook_id else f"{SITE}/vacancy/{vid}"

        salary = format_salary(
            doc.get("salaryFrom") or 0,
            doc.get("salaryTo") or 0,
            doc.get("salary") or 0,
            str(doc.get("salaryComment") or ""),
        )
        published = str(doc.get("dateTxt") or "").strip()
        if not published:
            raw_date = str(doc.get("date") or "")
            if raw_date:
                try:
                    dt = datetime.fromisoformat(raw_date.split(".")[0])
                    published = dt.strftime("%d.%m %H:%M")
                except ValueError:
                    published = raw_date[:16]

        badges = [str(b.get("name") or "") for b in doc.get("badges") or [] if isinstance(b, dict)]
        short_desc = str(doc.get("shortDescription") or "")
        city = str(doc.get("cityName") or "")
        title = str(doc.get("name") or "")
        remote = (
            force_remote
            or city.casefold() in ("другие страны", "інші країни")
            or any(hint in f"{title} {short_desc} {city}".casefold() for hint in REMOTE_HINTS)
        )

        return Vacancy(
            source=self.SOURCE,
            id=vid,
            title=title,
            url=url,
            company=str(doc.get("companyName") or ""),
            city=city,
            salary=salary,
            employment=" · ".join(x for x in badges if x),
            published=published,
            description=short_desc,
            remote=remote,
        )
