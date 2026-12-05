"""Слой хранения данных SQLite (схема, миграции, потокобезопасная запись)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    key          TEXT PRIMARY KEY,
    hash         TEXT NOT NULL,
    source       TEXT NOT NULL,
    title        TEXT,
    first_seen   TEXT NOT NULL,
    notified     INTEGER NOT NULL DEFAULT 0,
    url          TEXT DEFAULT '',
    company      TEXT DEFAULT '',
    city         TEXT DEFAULT '',
    salary       TEXT DEFAULT '',
    salary_sort  REAL NOT NULL DEFAULT 0,
    employment   TEXT DEFAULT '',
    published    TEXT DEFAULT '',
    description  TEXT DEFAULT '',
    remote       INTEGER NOT NULL DEFAULT 0,
    saved        INTEGER NOT NULL DEFAULT 0,
    hidden       INTEGER NOT NULL DEFAULT 0,
    cross_hash   TEXT DEFAULT '',
    stage        TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_seen_first_seen ON seen(first_seen);
CREATE INDEX IF NOT EXISTS idx_seen_source_hash ON seen(source, hash);
CREATE TABLE IF NOT EXISTS prefs (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS blocked_companies (
    name_norm    TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id   INTEGER UNIQUE,
    username      TEXT DEFAULT '',
    username_norm TEXT UNIQUE,
    display_name  TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    role          TEXT NOT NULL DEFAULT 'user',
    status        TEXT NOT NULL DEFAULT 'pending',
    paused        INTEGER NOT NULL DEFAULT 0,
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS user_vacancies (
    user_id     INTEGER NOT NULL,
    vacancy_key TEXT NOT NULL,
    notified    INTEGER NOT NULL DEFAULT 0,
    saved       INTEGER NOT NULL DEFAULT 0,
    hidden      INTEGER NOT NULL DEFAULT 0,
    stage       TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    first_seen  TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, vacancy_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (vacancy_key) REFERENCES seen(key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_uv_user_notif ON user_vacancies(user_id, notified, hidden, first_seen DESC);
CREATE INDEX IF NOT EXISTS idx_uv_user_saved ON user_vacancies(user_id, saved);
CREATE INDEX IF NOT EXISTS idx_uv_user_stage ON user_vacancies(user_id, stage);

CREATE TABLE IF NOT EXISTS user_blocked_companies (
    user_id      INTEGER NOT NULL,
    name_norm    TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (user_id, name_norm),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS invites (
    code       TEXT PRIMARY KEY,
    created_by INTEGER NOT NULL,
    max_uses   INTEGER NOT NULL DEFAULT 1,
    uses       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tg_login_tokens (
    code       TEXT PRIMARY KEY,
    status     TEXT NOT NULL DEFAULT 'pending',
    user_id    INTEGER,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
"""

MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("url", "TEXT DEFAULT ''"),
    ("company", "TEXT DEFAULT ''"),
    ("city", "TEXT DEFAULT ''"),
    ("salary", "TEXT DEFAULT ''"),
    ("salary_sort", "REAL NOT NULL DEFAULT 0"),
    ("employment", "TEXT DEFAULT ''"),
    ("published", "TEXT DEFAULT ''"),
    ("description", "TEXT DEFAULT ''"),
    ("remote", "INTEGER NOT NULL DEFAULT 0"),
    ("saved", "INTEGER NOT NULL DEFAULT 0"),
    ("hidden", "INTEGER NOT NULL DEFAULT 0"),
    ("cross_hash", "TEXT DEFAULT ''"),
    ("stage", "TEXT NOT NULL DEFAULT ''"),
    ("note", "TEXT NOT NULL DEFAULT ''"),
    ("updated_at", "TEXT NOT NULL DEFAULT ''"),
)


class DatabaseManager:
    """Управляет соединением aiosqlite, WAL/busy_timeout и сериализацией транзакций."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None
        self.write_lock = asyncio.Lock()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() не был вызван")
        return self._conn

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.path), timeout=10.0)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode = WAL")
        await self._conn.execute("PRAGMA synchronous = NORMAL")
        await self._conn.execute("PRAGMA busy_timeout = 5000")
        await self._conn.execute("PRAGMA foreign_keys = ON")
        await self._conn.executescript(SCHEMA)
        await self._migrate()
        await self._conn.execute("CREATE INDEX IF NOT EXISTS idx_seen_cross_hash ON seen(cross_hash)")
        await self._conn.execute("CREATE INDEX IF NOT EXISTS idx_seen_saved ON seen(saved)")
        await self._conn.execute("CREATE INDEX IF NOT EXISTS idx_seen_stage ON seen(stage)")
        await self._conn.execute("CREATE INDEX IF NOT EXISTS idx_seen_salary_sort ON seen(salary_sort)")
        await self._conn.commit()

    async def _migrate(self) -> None:
        async with self.conn.execute("PRAGMA table_info(seen)") as cur:
            existing = {row["name"] for row in await cur.fetchall()}
        for col, spec in MIGRATION_COLUMNS:
            if col not in existing:
                await self.conn.execute(f"ALTER TABLE seen ADD COLUMN {col} {spec}")

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
