"""Конфигурация приложения и потокобезопасное управление runtime-настройками."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()

ALL_SOURCES: tuple[str, ...] = ("workua", "rabota", "olx")
CRM_STAGES: tuple[str, ...] = ("", "applied", "interview", "offer", "rejected")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_CYR_RE = re.compile(r"[а-яА-ЯёЁіїєґІЇЄҐ]")
_LAT_RE = re.compile(r"[a-zA-Z]")
_MIXED_WORD_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁіїєґІЇЄҐ]+")
_HOMOGLYPH_MAP = str.maketrans({
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "I": "І",
    "K": "К", "M": "М", "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
    "a": "а", "c": "с", "e": "е", "i": "і", "k": "к", "o": "о",
    "p": "р", "x": "х", "y": "у",
})


def fix_cyrillic_homoglyphs(text: str) -> str:
    """Исправляет случайную латиницу внутри кириллических слов («Cумы» → «Сумы», «Kиев» → «Киев»)."""
    if not text:
        return ""

    def _fix_word(m: re.Match[str]) -> str:
        word = m.group(0)
        if _CYR_RE.search(word) and _LAT_RE.search(word):
            return word.translate(_HOMOGLYPH_MAP)
        return word

    return _MIXED_WORD_RE.sub(_fix_word, text)


def parse_csv(value: str | None) -> list[str]:
    """'python, backend; fastapi ' -> ['python', 'backend', 'fastapi']."""
    raw = value or ""
    return [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]


def _num(value: str | None, default: float) -> float:
    try:
        return float((value or "").strip().replace(",", "."))
    except (TypeError, ValueError):
        return default


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int((value or "").strip())
    except (TypeError, ValueError):
        return default


def _sources(value: str | None) -> list[str]:
    raw = parse_csv(value)
    if not raw:
        return list(ALL_SOURCES)
    valid = [s.casefold() for s in raw if s.casefold() in ALL_SOURCES]
    return list(dict.fromkeys(valid)) or list(ALL_SOURCES)


def normalize_hhmm(value: str | None, default: str) -> str:
    """Нормализует время вида '9:5' / '23:00' -> '09:05' / '23:00'."""
    raw = (value or "").strip()
    m = _TIME_RE.match(raw)
    if not m:
        return default
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"


def _to_minutes(hhmm: str) -> int:
    h, m = hhmm.split(":", 1)
    return int(h) * 60 + int(m)


def is_quiet_now(cfg: "Settings", now: datetime | None = None) -> bool:
    """True, если включены тихие часы и текущее локальное время попадает в интервал."""
    if not cfg.quiet_enabled:
        return False
    cur = now or datetime.now()
    cur_m = cur.hour * 60 + cur.minute
    start_m = _to_minutes(normalize_hhmm(cfg.quiet_start, "23:00"))
    end_m = _to_minutes(normalize_hhmm(cfg.quiet_end, "08:00"))
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


@dataclass
class Settings:
    """Единая конфигурация всех подсистем (парсеры, движок, Telegram, Web)."""

    bot_token: str = field(default_factory=lambda: os.getenv("BOT_TOKEN", "").strip())
    chat_id: int = field(default_factory=lambda: _int(os.getenv("CHAT_ID"), 0))

    db_path: Path = field(default_factory=lambda: Path(os.getenv("DB_PATH", "data/vacancies.db")))
    log_path: Path = field(default_factory=lambda: Path(os.getenv("LOG_PATH", "data/bot.log")))
    retention_days: int = field(default_factory=lambda: max(7, _int(os.getenv("RETENTION_DAYS"), 90)))

    # --- параметры поиска ---
    keywords: list[str] = field(default_factory=lambda: parse_csv(os.getenv("KEYWORDS", "python, backend, разработчик")))
    exclude: list[str] = field(default_factory=lambda: parse_csv(os.getenv("EXCLUDE", "senior, 1С, продажи")))
    require_all_keywords: bool = field(default_factory=lambda: os.getenv("REQUIRE_ALL_KEYWORDS", "0") == "1")
    cities: list[str] = field(default_factory=lambda: parse_csv(os.getenv("CITIES", "Киев, удалённо")))
    salary_min: float = field(default_factory=lambda: _num(os.getenv("SALARY_MIN"), 0.0))
    strict_salary: bool = field(default_factory=lambda: os.getenv("STRICT_SALARY", "0") == "1")
    employment: list[str] = field(default_factory=lambda: parse_csv(os.getenv("EMPLOYMENT", "")))

    # --- сайтовые фильтры выдачи ---
    no_experience: bool = field(default_factory=lambda: os.getenv("NO_EXPERIENCE", "1") == "1")
    disability: bool = field(default_factory=lambda: os.getenv("DISABILITY", "1") == "1")
    no_cv: bool = field(default_factory=lambda: os.getenv("NO_CV", "0") == "1")
    students: bool = field(default_factory=lambda: os.getenv("STUDENTS", "0") == "1")
    reservation: bool = field(default_factory=lambda: os.getenv("RESERVATION", "0") == "1")
    no_agencies: bool = field(default_factory=lambda: os.getenv("NO_AGENCIES", "0") == "1")
    has_phone: bool = field(default_factory=lambda: os.getenv("HAS_PHONE", "0") == "1")
    no_military: bool = field(default_factory=lambda: os.getenv("NO_MILITARY", "0") == "1")
    no_medical: bool = field(default_factory=lambda: os.getenv("NO_MEDICAL", "0") == "1")

    # --- шаблон быстрого отклика (визитка без резюме) ---
    reply_template: str = field(
        default_factory=lambda: os.getenv(
            "REPLY_TEMPLATE",
            "Здравствуйте! Интересует вакансия «{title}». Готов обсудить детали и приступить к работе.",
        ).strip()
    )

    # --- источники, дедупликация и анти-флуд ---
    enabled_sources: list[str] = field(default_factory=lambda: _sources(os.getenv("ENABLED_SOURCES", "")))
    cross_source_dedup: bool = field(default_factory=lambda: os.getenv("CROSS_SOURCE_DEDUP", "1") == "1")
    max_send_per_cycle: int = field(default_factory=lambda: max(1, _int(os.getenv("MAX_SEND_PER_CYCLE"), 10)))
    olx_category_id: str = field(default_factory=lambda: os.getenv("OLX_CATEGORY_ID", "").strip())

    # --- тихие часы ---
    quiet_enabled: bool = field(default_factory=lambda: os.getenv("QUIET_ENABLED", "0") == "1")
    quiet_start: str = field(default_factory=lambda: normalize_hhmm(os.getenv("QUIET_START"), "23:00"))
    quiet_end: str = field(default_factory=lambda: normalize_hhmm(os.getenv("QUIET_END"), "08:00"))

    # --- конвертация зарплаты в грн ---
    usd_rate: float = field(default_factory=lambda: _num(os.getenv("USD_RATE"), 41.5))
    eur_rate: float = field(default_factory=lambda: _num(os.getenv("EUR_RATE"), 45.0))

    # --- тайминги и сеть ---
    check_interval: float = field(default_factory=lambda: _num(os.getenv("CHECK_INTERVAL"), 180.0))
    timeout: float = field(default_factory=lambda: _num(os.getenv("HTTP_TIMEOUT"), 25.0))
    tg_pause: float = field(default_factory=lambda: _num(os.getenv("TG_PAUSE"), 1.5))

    # --- локальный Web-дашборд, Telegram Mini App и безопасность ---
    web_enabled: bool = field(default_factory=lambda: os.getenv("WEB_ENABLED", "1") != "0")
    web_host: str = field(default_factory=lambda: os.getenv("WEB_HOST", "127.0.0.1").strip() or "127.0.0.1")
    web_port: int = field(default_factory=lambda: _int(os.getenv("WEB_PORT"), 8080))
    web_token: str = field(default_factory=lambda: os.getenv("WEB_TOKEN", "").strip())
    web_public_url: str = field(default_factory=lambda: os.getenv("WEB_PUBLIC_URL", "").strip().rstrip("/"))
    miniapp_tunnel: str = field(default_factory=lambda: os.getenv("MINIAPP_TUNNEL", "cloudflared").strip().lower())

    def apply_updates(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Валидирует и применяет частичное обновление настроек, возвращая нормализованный словарь изменённых полей."""
        applied: dict[str, Any] = {}

        for list_field in ("keywords", "exclude", "cities", "employment"):
            if list_field in updates and isinstance(updates[list_field], list):
                cleaned = [fix_cyrillic_homoglyphs(str(x).strip()) for x in updates[list_field] if str(x).strip()]
                setattr(self, list_field, cleaned)
                applied[list_field] = cleaned

        if "enabled_sources" in updates and isinstance(updates["enabled_sources"], list):
            valid = list(
                dict.fromkeys(
                    str(s).casefold().strip()
                    for s in updates["enabled_sources"]
                    if str(s).casefold().strip() in ALL_SOURCES
                )
            )
            if valid:
                self.enabled_sources = valid
                applied["enabled_sources"] = valid

        if "salary_min" in updates:
            try:
                self.salary_min = max(0.0, float(updates["salary_min"]))
                applied["salary_min"] = self.salary_min
            except (TypeError, ValueError):
                pass

        if "check_interval" in updates:
            try:
                self.check_interval = max(30.0, float(updates["check_interval"]))
                applied["check_interval"] = self.check_interval
            except (TypeError, ValueError):
                pass

        if "max_send_per_cycle" in updates:
            try:
                self.max_send_per_cycle = max(1, min(100, int(updates["max_send_per_cycle"])))
                applied["max_send_per_cycle"] = self.max_send_per_cycle
            except (TypeError, ValueError):
                pass

        for bool_field in (
            "no_experience",
            "disability",
            "no_cv",
            "students",
            "reservation",
            "no_agencies",
            "has_phone",
            "no_military",
            "no_medical",
            "strict_salary",
            "require_all_keywords",
            "cross_source_dedup",
            "quiet_enabled",
        ):
            if bool_field in updates:
                val = bool(updates[bool_field])
                setattr(self, bool_field, val)
                applied[bool_field] = val

        if "reply_template" in updates:
            self.reply_template = str(updates["reply_template"] or "").strip()[:800]
            applied["reply_template"] = self.reply_template

        if "quiet_start" in updates:
            self.quiet_start = normalize_hhmm(str(updates["quiet_start"]), self.quiet_start)
            applied["quiet_start"] = self.quiet_start

        if "quiet_end" in updates:
            self.quiet_end = normalize_hhmm(str(updates["quiet_end"]), self.quiet_end)
            applied["quiet_end"] = self.quiet_end

        if "chat_id" in updates:
            try:
                self.chat_id = int(updates["chat_id"])
                applied["chat_id"] = self.chat_id
            except (TypeError, ValueError):
                pass

        return applied

    def user_profile_dict(self) -> dict[str, Any]:
        """Персональные настройки поиска конкретного пользователя (сериализуются в users.settings_json)."""
        return {
            "keywords": list(self.keywords),
            "exclude": list(self.exclude),
            "cities": list(self.cities),
            "employment": list(self.employment),
            "salary_min": self.salary_min,
            "strict_salary": self.strict_salary,
            "require_all_keywords": self.require_all_keywords,
            "no_experience": self.no_experience,
            "disability": self.disability,
            "no_cv": self.no_cv,
            "students": self.students,
            "reservation": self.reservation,
            "no_agencies": self.no_agencies,
            "has_phone": self.has_phone,
            "no_military": self.no_military,
            "no_medical": self.no_medical,
            "reply_template": self.reply_template,
            "cross_source_dedup": self.cross_source_dedup,
            "enabled_sources": list(self.enabled_sources),
            "max_send_per_cycle": self.max_send_per_cycle,
            "quiet_enabled": self.quiet_enabled,
            "quiet_start": self.quiet_start,
            "quiet_end": self.quiet_end,
        }

    def for_user(self, profile: dict[str, Any] | None = None, *, chat_id: int = 0) -> "Settings":
        """Создаёт изолированную копию Settings с персональными настройками пользователя."""
        clone = replace(
            self,
            keywords=list(self.keywords),
            exclude=list(self.exclude),
            cities=list(self.cities),
            employment=list(self.employment),
            enabled_sources=list(self.enabled_sources),
            chat_id=int(chat_id),
        )
        if profile and isinstance(profile, dict):
            clone.apply_updates(profile)
        return clone

    def to_public_dict(self) -> dict[str, Any]:
        """Безопасное представление настроек для Web API (без секретов bot_token / web_token)."""
        return {
            "keywords": list(self.keywords),
            "exclude": list(self.exclude),
            "cities": list(self.cities),
            "employment": list(self.employment),
            "salary_min": self.salary_min,
            "strict_salary": self.strict_salary,
            "require_all_keywords": self.require_all_keywords,
            "no_experience": self.no_experience,
            "disability": self.disability,
            "no_cv": self.no_cv,
            "students": self.students,
            "reservation": self.reservation,
            "no_agencies": self.no_agencies,
            "has_phone": self.has_phone,
            "no_military": self.no_military,
            "no_medical": self.no_medical,
            "reply_template": self.reply_template,
            "cross_source_dedup": self.cross_source_dedup,
            "enabled_sources": list(self.enabled_sources),
            "check_interval": self.check_interval,
            "max_send_per_cycle": self.max_send_per_cycle,
            "quiet_enabled": self.quiet_enabled,
            "quiet_start": self.quiet_start,
            "quiet_end": self.quiet_end,
            "all_sources": list(ALL_SOURCES),
            "auth_enabled": bool(self.web_token),
            "web_public_url": self.web_public_url,
        }


settings = Settings()


def setup_logging(log_path: Path | None = None, level: int = logging.INFO) -> None:
    """Настраивает консольный лог и ротируемый лог-файл (UTF-8, до 2 МБ × 3 файла)."""
    root = logging.getLogger()
    if root.handlers:
        return

    root.setLevel(level)
    if sys.stderr is not None:
        fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)

    target_log = log_path or settings.log_path
    try:
        target_log.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            target_log,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        )
        root.addHandler(file_handler)
    except OSError:
        pass

    for noisy in ("httpx", "httpcore", "aiogram", "aiohttp.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
