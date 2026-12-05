"""Реестр всех доступных парсеров."""

from __future__ import annotations

from app.parsers.base import BaseParser
from app.parsers.olx import OlxParser
from app.parsers.rabota import RabotaParser
from app.parsers.workua import WorkUaParser

PARSERS: tuple[BaseParser, ...] = (WorkUaParser(), RabotaParser(), OlxParser())
PARSER_MAP: dict[str, BaseParser] = {p.SOURCE: p for p in PARSERS}

__all__ = ["BaseParser", "PARSERS", "PARSER_MAP", "WorkUaParser", "RabotaParser", "OlxParser"]
