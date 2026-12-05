"""Базовый контракт и общие утилиты для парсеров вакансий."""

from __future__ import annotations

from abc import ABC, abstractmethod
import re
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:  # pragma: no cover
    from app.config import Settings
    from app.core.http import Fetcher
    from app.core.models import Vacancy


def clean_node(node) -> str:
    """Извлекает очищенный текст из BeautifulSoup-узла."""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node is not None else ""


def build_search_terms(settings: "Settings", *, max_terms: int = 8) -> list[str]:
    """Строит список поисковых запросов с учётом require_all_keywords."""
    kws = [k.strip() for k in settings.keywords if k.strip()]
    if not kws:
        return [""]
    if settings.require_all_keywords:
        return [" ".join(kws[:6])]
    return kws[:max_terms]


class BaseParser(ABC):
    """Абстрактный парсер площадки вакансий."""

    SOURCE: ClassVar[str]
    NAME: ClassVar[str]

    @abstractmethod
    async def parse(self, fetcher: "Fetcher", settings: "Settings") -> list["Vacancy"]:
        """Возвращает свежую выборку вакансий с сайта."""
