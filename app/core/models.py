"""Доменные модели: Vacancy, SourceHealth, CycleReport."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse


def _clean(value: str, limit: int = 150) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def sanitize_http_url(url: str) -> str:
    """Разрешает только валидные http/https ссылки без пробелов — защита от XSS и BUTTON_URL_INVALID."""
    cleaned = _clean(url, 500)
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.casefold() in ("http", "https") and parsed.netloc:
        return cleaned
    return ""


def normalize_company(name: str) -> str:
    """Нормализация имени компании для чёрного списка и кросс-сайт дедупликации."""
    s = (name or "").casefold().replace("ё", "е")
    s = re.sub(r"[\"'«»„“.,;:()\-–—/]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_title(title: str) -> str:
    s = (title or "").casefold().replace("ё", "е")
    s = re.sub(r"[\"'«»„“.,;:()\-–—/]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


@dataclass(slots=True)
class Vacancy:
    """Единая модель вакансии для всех источников."""

    source: str
    id: str
    title: str
    url: str
    company: str = ""
    city: str = ""
    salary: str = ""
    employment: str = ""
    published: str = ""
    description: str = ""
    remote: bool = False

    def __post_init__(self) -> None:
        self.title = _clean(self.title)
        self.url = sanitize_http_url(self.url)
        self.company = _clean(self.company, 100)
        self.city = _clean(self.city, 80)
        self.salary = _clean(self.salary, 80)
        self.employment = _clean(self.employment, 160)
        self.published = _clean(self.published, 40)
        self.description = _clean(self.description, 500)

    @property
    def dedup_id(self) -> str:
        return f"{self.source}:{self.id}"

    @property
    def content_hash(self) -> str:
        """Хэш внутри одного сайта.

        - Если компания указана: title|company (ловит перезаливы работодателя с новым id).
        - Если компании нет (часто на OLX), но заголовок длинный и специфичный (>= 22 симв., >= 3 слов):
          source|title|city|salary (ловит дубли одного спамера с разными id и запятыми).
        - Для коротких общих заголовков без компании ('Водій', 'Python Dev'): source|id|title,
          чтобы разные работодатели не схлопывались.
        """
        title_norm = normalize_title(self.title)
        company_norm = normalize_company(self.company)
        if company_norm:
            base = f"{title_norm}|{company_norm}"
        elif len(title_norm) >= 22 and len(title_norm.split()) >= 3:
            base = f"{self.source}|{title_norm}|{normalize_title(self.city)}|{normalize_title(self.salary)}"
        else:
            base = f"{self.source}|{self.id}|{title_norm}"
        return hashlib.md5(base.encode("utf-8")).hexdigest()

    @property
    def cross_hash(self) -> str:
        """Кросс-сайтовый хэш (только при известной компании)."""
        company_norm = normalize_company(self.company)
        title_norm = normalize_title(self.title)
        if not company_norm or not title_norm:
            return ""
        return hashlib.md5(f"{title_norm}|{company_norm}".encode("utf-8")).hexdigest()


@dataclass(slots=True)
class SourceHealth:
    """Состояние последнего прогона одного парсера."""

    source: str
    name: str
    state: str = ""          # "" | "ok" | "error"
    detail: str = "ещё не запускался"
    updated_at: str = ""


@dataclass(slots=True)
class CycleReport:
    """Итоги одного цикла опроса всех источников."""

    found: int = 0
    passing: int = 0
    fresh: int = 0
    sent: int = 0
    queued: int = 0
    errors: int = 0
    quiet_mode: bool = False
    morning_wakeup: bool = False
    fresh_vacancies: list[Vacancy] = field(default_factory=list)

    def to_dict(self) -> dict[str, int | bool]:
        return {
            "found": self.found,
            "passing": self.passing,
            "fresh": self.fresh,
            "sent": self.sent,
            "queued": self.queued,
            "errors": self.errors,
            "quiet_mode": self.quiet_mode,
            "morning_wakeup": self.morning_wakeup,
        }
