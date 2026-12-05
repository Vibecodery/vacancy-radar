"""Мультипользовательский репозиторий: аккаунты, сессии, инвайты, вакансии, CRM и аналитика."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import time
from typing import Any

import aiosqlite

from app.config import ALL_SOURCES, CRM_STAGES, Settings, parse_csv, settings as default_settings
from app.core.analytics import compute_market_analytics
from app.core.filters import norm_text, salary_uah, token_in_text
from app.core.models import Vacancy, normalize_company
from app.storage.db import DatabaseManager
from app.core.security import generate_invite_code, generate_token, hash_password, hash_session_token, verify_password

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _placeholders(items: list[Any]) -> str:
    return ",".join("?" * len(items))


def _decode_list_pref(raw: str) -> list[str]:
    stripped = raw.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        try:
            arr = json.loads(stripped)
            if isinstance(arr, list):
                return [str(x).strip() for x in arr if str(x).strip()]
        except json.JSONDecodeError:
            pass
    return parse_csv(stripped)


def _query_matches(row: aiosqlite.Row, query: str) -> bool:
    """Unicode-поиск без учёта регистра с поддержкой RU/UK синонимов профессий."""
    raw = (query or "").strip()
    if not raw:
        return True
    hay = norm_text(
        f"{row['title'] or ''} {row['company'] or ''} {row['city'] or ''} "
        f"{row['description'] or ''} {row['employment'] or ''} {row['note'] or ''}"
    )
    groups = [g.strip() for g in raw.replace(";", ",").split(",") if g.strip()]
    for group in groups:
        words = [w for w in group.split() if w]
        if words and all(token_in_text(w, hay) for w in words):
            return True
    return False


def _row_to_vacancy(row: aiosqlite.Row) -> Vacancy:
    key = str(row["key"])
    src = str(row["source"])
    vid = key.split(":", 1)[1] if ":" in key else key
    return Vacancy(
        source=src,
        id=vid,
        title=str(row["title"] or ""),
        url=str(row["url"] or ""),
        company=str(row["company"] or ""),
        city=str(row["city"] or ""),
        salary=str(row["salary"] or ""),
        employment=str(row["employment"] or ""),
        published=str(row["published"] or ""),
        description=str(row["description"] or ""),
        remote=bool(row["remote"]),
    )


def _row_to_dict(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "key": row["key"],
        "source": row["source"],
        "title": row["title"] or "",
        "url": row["url"] or "",
        "company": row["company"] or "",
        "city": row["city"] or "",
        "salary": row["salary"] or "",
        "salary_sort": float(row["salary_sort"] or 0.0),
        "employment": row["employment"] or "",
        "published": row["published"] or "",
        "description": row["description"] or "",
        "remote": bool(row["remote"]),
        "first_seen": row["first_seen"] or "",
        "notified": int(row["notified"]),
        "saved": bool(row["saved"]),
        "hidden": bool(row["hidden"]),
        "stage": row["stage"] or "",
        "note": row["note"] or "",
        "updated_at": row["updated_at"] or "",
    }


def _row_to_user(row: aiosqlite.Row) -> dict[str, Any]:
    try:
        profile = json.loads(row["settings_json"] or "{}")
        if not isinstance(profile, dict):
            profile = {}
    except json.JSONDecodeError:
        profile = {}
    return {
        "id": int(row["id"]),
        "telegram_id": int(row["telegram_id"]) if row["telegram_id"] is not None else None,
        "username": row["username"] or "",
        "display_name": row["display_name"] or row["username"] or f"User #{row['id']}",
        "has_password": bool(row["password_hash"]),
        "role": row["role"] or "user",
        "status": row["status"] or "pending",
        "paused": bool(row["paused"]),
        "settings": profile,
        "created_at": row["created_at"] or "",
        "last_seen_at": row["last_seen_at"] or "",
    }


def _default_new_user_profile() -> dict[str, Any]:
    """Чистый профиль для нового пользователя (без наследования чужих городов и фильтров)."""
    return {
        "keywords": [],
        "exclude": [],
        "cities": [],
        "employment": [],
        "salary_min": 0.0,
        "strict_salary": False,
        "require_all_keywords": False,
        "no_experience": False,
        "disability": False,
        "no_cv": False,
        "students": False,
        "reservation": False,
        "no_agencies": False,
        "has_phone": False,
        "no_military": True,
        "no_medical": False,
        "reply_template": "Здравствуйте! Интересует вакансия «{title}». Готов обсудить детали и приступить к работе.",
        "cross_source_dedup": True,
        "enabled_sources": list(ALL_SOURCES),
        "max_send_per_cycle": 10,
        "quiet_enabled": False,
        "quiet_start": "23:00",
        "quiet_end": "08:00",
        "seeded_sources": [],
    }


class Storage:
    """Единый потокобезопасный мультипользовательский репозиторий."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._dbm = DatabaseManager(self.path)
        self._admin_user_id: int = 1

    @property
    def db(self) -> aiosqlite.Connection:
        return self._dbm.conn

    @property
    def admin_user_id(self) -> int:
        return self._admin_user_id

    def _uid(self, user_id: int | None) -> int:
        return self._admin_user_id if user_id is None else int(user_id)

    async def connect(self, cfg: Settings | None = None) -> None:
        target = cfg or default_settings
        await self._dbm.connect()
        await self._backfill_salary_sort(target)
        await self.ensure_admin_and_migrate(target)

    async def close(self) -> None:
        await self._dbm.close()

    async def _backfill_salary_sort(self, cfg: Settings) -> None:
        async with self.db.execute(
            "SELECT key, salary FROM seen WHERE salary != '' AND salary_sort = 0 LIMIT 500"
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            return
        updates = [(salary_uah(r["salary"], cfg) or 0.0, r["key"]) for r in rows]
        async with self._dbm.write_lock:
            await self.db.executemany("UPDATE seen SET salary_sort = ? WHERE key = ?", updates)
            await self.db.commit()

    # ── однократная миграция legacy-данных в профиль админа (user #1) ────────
    async def ensure_admin_and_migrate(self, cfg: Settings | None = None) -> dict[str, Any]:
        target = cfg or default_settings
        async with self.db.execute("SELECT * FROM users ORDER BY id ASC LIMIT 1") as cur:
            first_user = await cur.fetchone()

        if first_user is None:
            # Подтягиваем legacy prefs в копию Settings, чтобы сохранить текущие настройки владельца
            legacy_cfg = target.for_user(chat_id=target.chat_id)
            legacy_seeded = await self._load_legacy_prefs_into(legacy_cfg)
            profile = legacy_cfg.user_profile_dict()
            profile["seeded_sources"] = sorted(legacy_seeded)
            now = _now()
            tg_id = legacy_cfg.chat_id if legacy_cfg.chat_id != 0 else None

            async with self._dbm.write_lock:
                cur_ins = await self.db.execute(
                    "INSERT INTO users(telegram_id, username, username_norm, display_name, password_hash, "
                    "role, status, paused, settings_json, created_at, last_seen_at) "
                    "VALUES(?, '', NULL, 'Админ', '', 'admin', 'active', 0, ?, ?, ?)",
                    (tg_id, json.dumps(profile, ensure_ascii=False), now, now),
                )
                admin_id = int(cur_ins.lastrowid)
                # Переносим историю вакансий и ЧС владельца в персональные таблицы
                await self.db.execute(
                    """
                    INSERT OR IGNORE INTO user_vacancies(
                        user_id, vacancy_key, notified, saved, hidden, stage, note, first_seen, updated_at
                    )
                    SELECT ?, key, notified, saved, hidden, stage, note, first_seen, updated_at FROM seen
                    """,
                    (admin_id,),
                )
                await self.db.execute(
                    """
                    INSERT OR IGNORE INTO user_blocked_companies(user_id, name_norm, display_name, created_at)
                    SELECT ?, name_norm, display_name, created_at FROM blocked_companies
                    """,
                    (admin_id,),
                )
                await self.db.commit()
            self._admin_user_id = admin_id
            # Синхронизируем target с legacy prefs
            target.apply_updates(profile)
            if tg_id and target.chat_id == 0:
                target.chat_id = tg_id
            return (await self.get_user(admin_id)) or {}

        # Ищем главного админа
        async with self.db.execute("SELECT * FROM users WHERE role = 'admin' ORDER BY id ASC LIMIT 1") as cur:
            admin_row = await cur.fetchone()
        admin = admin_row or first_user
        self._admin_user_id = int(admin["id"])

        # Если chat_id появился позже в .env, привязываем к админу
        if target.chat_id != 0 and admin["telegram_id"] is None:
            async with self._dbm.write_lock:
                await self.db.execute(
                    "UPDATE users SET telegram_id = ? WHERE id = ?",
                    (target.chat_id, self._admin_user_id),
                )
                await self.db.commit()

        return _row_to_user(admin)

    async def _load_legacy_prefs_into(self, target: Settings) -> set[str]:
        async with self.db.execute("SELECT key, value FROM prefs") as cur:
            prefs = {r["key"]: r["value"] for r in await cur.fetchall() if r["value"] is not None}

        updates: dict[str, Any] = {}
        if target.chat_id == 0 and "chat_id" in prefs:
            updates["chat_id"] = prefs["chat_id"].strip()
        for list_key in ("keywords", "exclude", "cities", "employment", "enabled_sources"):
            if list_key in prefs:
                updates[list_key] = _decode_list_pref(prefs[list_key])
        for num_key in ("salary_min", "check_interval", "max_send_per_cycle"):
            if num_key in prefs:
                updates[num_key] = prefs[num_key].strip()
        for bool_key in (
            "no_experience", "disability", "no_cv", "students", "reservation",
            "no_agencies", "has_phone", "no_military", "no_medical", "strict_salary",
            "require_all_keywords", "cross_source_dedup", "quiet_enabled",
        ):
            if bool_key in prefs:
                updates[bool_key] = prefs[bool_key].strip() == "1"
        for str_key in ("quiet_start", "quiet_end", "reply_template"):
            if str_key in prefs:
                updates[str_key] = prefs[str_key]
        target.apply_updates(updates)

        seeded: set[str] = set()
        for src in ALL_SOURCES:
            if prefs.get(f"seeded:{src}") == "1":
                seeded.add(src)
        if not seeded:
            async with self.db.execute("SELECT DISTINCT source FROM seen") as cur:
                for r in await cur.fetchall():
                    if r["source"]:
                        seeded.add(str(r["source"]))
        return seeded

    # ── prefs (глобальные настройки вроде check_interval) ────────────────────
    async def get_pref(self, key: str) -> str | None:
        async with self.db.execute("SELECT value FROM prefs WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        return row["value"] if row else None

    async def save_pref(self, key: str, value: str) -> None:
        async with self._dbm.write_lock:
            await self.db.execute(
                "INSERT INTO prefs(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            await self.db.commit()

    async def apply_to_settings(self, cfg: Settings | None = None) -> None:
        """Синхронизирует глобальный Settings с настройками админа и legacy prefs."""
        target = cfg or default_settings
        admin = await self.get_user(self._admin_user_id)
        if admin:
            profile = dict(admin["settings"])
            profile.pop("seeded_sources", None)
            target.apply_updates(profile)
        # Подхватываем также прямые записи в prefs (check_interval, chat_id или legacy CSV)
        await self._load_legacy_prefs_into(target)
        if target.chat_id == 0 and admin and admin["telegram_id"]:
            target.chat_id = int(admin["telegram_id"])
        if admin:
            profile = dict(admin["settings"])
            profile.pop("seeded_sources", None)
            for k in ("keywords", "exclude"):
                if k in profile and profile[k]:
                    target.apply_updates({k: profile[k]})

    async def update_and_save_settings(
        self,
        updates: dict[str, Any],
        cfg: Settings | None = None,
        *,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Атомарно обновляет персональные настройки пользователя (и check_interval для админа)."""
        uid = self._uid(user_id)
        base_cfg = cfg or default_settings
        user = await self.get_user(uid)
        if user is None:
            return {}

        is_admin = user["role"] == "admin"
        user_cfg = self.build_user_settings(user, base_cfg)
        clean_updates = dict(updates)
        if not is_admin:
            clean_updates.pop("check_interval", None)
            clean_updates.pop("chat_id", None)

        applied = user_cfg.apply_updates(clean_updates)
        if not applied:
            return applied

        # Сохраняем обновлённый профиль пользователя в users.settings_json
        new_profile = user_cfg.user_profile_dict()
        new_profile["seeded_sources"] = list(user["settings"].get("seeded_sources") or [])
        async with self._dbm.write_lock:
            await self.db.execute(
                "UPDATE users SET settings_json = ?, last_seen_at = ? WHERE id = ?",
                (json.dumps(new_profile, ensure_ascii=False), _now(), uid),
            )
            if is_admin and "chat_id" in applied and applied["chat_id"]:
                await self.db.execute(
                    "UPDATE users SET telegram_id = ? WHERE id = ?",
                    (int(applied["chat_id"]), uid),
                )
            if is_admin and "check_interval" in applied:
                await self.db.execute(
                    "INSERT INTO prefs(key, value) VALUES('check_interval', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (f"{float(applied['check_interval']):.0f}",),
                )
            await self.db.commit()

        # Для админа держим base_cfg в синхронизации (обратная совместимость)
        if uid == self._admin_user_id:
            base_cfg.apply_updates(applied)
        elif is_admin and "check_interval" in applied:
            base_cfg.apply_updates({"check_interval": applied["check_interval"]})

        return applied

    # ── управление пользователями, ролями и авторизацией ─────────────────────
    @staticmethod
    def build_user_settings(user: dict[str, Any], base_cfg: Settings | None = None) -> Settings:
        base = base_cfg or default_settings
        profile = dict(user.get("settings") or {})
        profile.pop("seeded_sources", None)
        return base.for_user(profile, chat_id=int(user.get("telegram_id") or 0))

    async def get_user_settings(self, user_id: int | None = None, base_cfg: Settings | None = None) -> Settings:
        uid = self._uid(user_id)
        user = await self.get_user(uid)
        if user is None:
            return (base_cfg or default_settings).for_user()
        return self.build_user_settings(user, base_cfg)

    async def get_user(self, user_id: int) -> dict[str, Any] | None:
        async with self.db.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)) as cur:
            row = await cur.fetchone()
        return _row_to_user(row) if row else None

    async def get_admin_user(self) -> dict[str, Any] | None:
        return await self.get_user(self._admin_user_id)

    async def get_user_by_telegram(self, telegram_id: int) -> dict[str, Any] | None:
        async with self.db.execute("SELECT * FROM users WHERE telegram_id = ?", (int(telegram_id),)) as cur:
            row = await cur.fetchone()
        return _row_to_user(row) if row else None

    async def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        norm = (username or "").strip().casefold()
        if not norm:
            return None
        async with self.db.execute("SELECT * FROM users WHERE username_norm = ?", (norm,)) as cur:
            row = await cur.fetchone()
        return _row_to_user(row) if row else None

    async def list_users(self) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM users ORDER BY CASE role WHEN 'admin' THEN 0 ELSE 1 END, id ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_user(r) for r in rows]

    async def list_active_users(self) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM users WHERE status = 'active' ORDER BY id ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_user(r) for r in rows]

    async def create_user(
        self,
        *,
        telegram_id: int | None = None,
        username: str = "",
        display_name: str = "",
        password: str = "",
        role: str = "user",
        status: str = "pending",
        initial_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_user = (username or "").strip()
        user_norm = clean_user.casefold() if clean_user else None
        if clean_user and not USERNAME_RE.match(clean_user):
            raise ValueError("Логин должен содержать 3–32 символа (латиница, цифры, _ . -)")
        if password and len(password) < 4:
            raise ValueError("Пароль должен быть не короче 4 символов")

        profile = _default_new_user_profile()
        if initial_settings:
            profile.update(initial_settings)
        pw_hash = hash_password(password) if password else ""
        disp = (display_name or clean_user or (f"TG {telegram_id}" if telegram_id else "Пользователь")).strip()[:80]
        now = _now()

        async with self._dbm.write_lock:
            cur = await self.db.execute(
                "INSERT INTO users(telegram_id, username, username_norm, display_name, password_hash, "
                "role, status, paused, settings_json, created_at, last_seen_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (
                    int(telegram_id) if telegram_id else None,
                    clean_user,
                    user_norm,
                    disp,
                    pw_hash,
                    role if role in ("admin", "user") else "user",
                    status if status in ("active", "pending", "banned") else "pending",
                    json.dumps(profile, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            uid = int(cur.lastrowid)
            await self.db.commit()
        return (await self.get_user(uid)) or {}

    async def update_user_meta(
        self,
        user_id: int,
        *,
        status: str | None = None,
        role: str | None = None,
        paused: bool | None = None,
        display_name: str | None = None,
        telegram_id: int | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = ["last_seen_at = ?"]
        vals: list[Any] = [_now()]
        if status in ("active", "pending", "banned"):
            sets.append("status = ?")
            vals.append(status)
        if role in ("admin", "user"):
            sets.append("role = ?")
            vals.append(role)
        if paused is not None:
            sets.append("paused = ?")
            vals.append(1 if paused else 0)
        if display_name is not None:
            sets.append("display_name = ?")
            vals.append(display_name.strip()[:80])
        if telegram_id is not None:
            sets.append("telegram_id = ?")
            vals.append(int(telegram_id))
        vals.append(int(user_id))
        async with self._dbm.write_lock:
            await self.db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", vals)
            await self.db.commit()
        return await self.get_user(user_id)

    async def set_user_credentials(self, user_id: int, username: str, password: str) -> dict[str, Any]:
        clean_user = (username or "").strip()
        if not USERNAME_RE.match(clean_user):
            raise ValueError("Логин должен содержать 3–32 символа (латиница, цифры, _ . -)")
        if len(password or "") < 4:
            raise ValueError("Пароль должен быть не короче 4 символов")
        norm = clean_user.casefold()
        async with self.db.execute(
            "SELECT id FROM users WHERE username_norm = ? AND id != ?", (norm, int(user_id))
        ) as cur:
            if await cur.fetchone() is not None:
                raise ValueError("Этот логин уже занят")
        pw_hash = hash_password(password)
        async with self._dbm.write_lock:
            await self.db.execute(
                "UPDATE users SET username = ?, username_norm = ?, password_hash = ?, last_seen_at = ? WHERE id = ?",
                (clean_user, norm, pw_hash, _now(), int(user_id)),
            )
            await self.db.commit()
        return (await self.get_user(user_id)) or {}

    async def authenticate_password(self, username: str, password: str) -> dict[str, Any] | None:
        norm = (username or "").strip().casefold()
        if not norm or not password:
            return None
        async with self.db.execute("SELECT * FROM users WHERE username_norm = ?", (norm,)) as cur:
            row = await cur.fetchone()
        if row is None or not verify_password(password, row["password_hash"] or ""):
            return None
        return _row_to_user(row)

    async def delete_user(self, user_id: int) -> bool:
        if int(user_id) == self._admin_user_id:
            return False
        async with self._dbm.write_lock:
            cur = await self.db.execute("DELETE FROM users WHERE id = ?", (int(user_id),))
            await self.db.commit()
        return (cur.rowcount or 0) > 0

    # ── cookie-сессии браузера ───────────────────────────────────────────────
    async def create_session(self, user_id: int, *, ttl_days: int = 30) -> str:
        raw_token = generate_token(28)
        token_hash = hash_session_token(raw_token)
        expires_at = int(time.time()) + ttl_days * 86400
        async with self._dbm.write_lock:
            await self.db.execute(
                "INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES(?, ?, ?, ?)",
                (token_hash, int(user_id), _now(), expires_at),
            )
            await self.db.execute("DELETE FROM sessions WHERE expires_at < ?", (int(time.time()),))
            await self.db.commit()
        return raw_token

    async def get_user_by_session(self, raw_token: str) -> dict[str, Any] | None:
        if not raw_token:
            return None
        token_hash = hash_session_token(raw_token)
        async with self.db.execute(
            """
            SELECT u.* FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (token_hash, int(time.time())),
        ) as cur:
            row = await cur.fetchone()
        return _row_to_user(row) if row else None

    async def delete_session(self, raw_token: str) -> None:
        if not raw_token:
            return
        async with self._dbm.write_lock:
            await self.db.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_session_token(raw_token),))
            await self.db.commit()

    # ── инвайт-коды ──────────────────────────────────────────────────────────
    async def create_invite(self, created_by: int | None = None, *, max_uses: int = 1) -> dict[str, Any]:
        uid = self._uid(created_by)
        code = generate_invite_code()
        now = _now()
        async with self._dbm.write_lock:
            await self.db.execute(
                "INSERT INTO invites(code, created_by, max_uses, uses, created_at) VALUES(?, ?, ?, 0, ?)",
                (code, uid, max(1, int(max_uses)), now),
            )
            await self.db.commit()
        return {"code": code, "created_by": uid, "max_uses": max(1, int(max_uses)), "uses": 0, "created_at": now}

    async def list_invites(self) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT code, created_by, max_uses, uses, created_at FROM invites WHERE uses < max_uses ORDER BY created_at DESC"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def revoke_invite(self, code: str) -> bool:
        async with self._dbm.write_lock:
            cur = await self.db.execute("DELETE FROM invites WHERE code = ?", (code.strip().upper(),))
            await self.db.commit()
        return (cur.rowcount or 0) > 0

    async def consume_invite(self, code: str) -> bool:
        clean = (code or "").strip().upper()
        if not clean:
            return False
        async with self._dbm.write_lock:
            cur = await self.db.execute(
                "UPDATE invites SET uses = uses + 1 WHERE code = ? AND uses < max_uses",
                (clean,),
            )
            await self.db.commit()
        return (cur.rowcount or 0) > 0

    # ── 1-tap «Войти через Telegram» для внешнего браузера ───────────────────
    async def create_tg_login_token(self, *, ttl_sec: int = 300) -> str:
        code = generate_token(18)
        now_ts = int(time.time())
        async with self._dbm.write_lock:
            await self.db.execute(
                "INSERT INTO tg_login_tokens(code, status, user_id, created_at, expires_at) VALUES(?, 'pending', NULL, ?, ?)",
                (code, now_ts, now_ts + ttl_sec),
            )
            await self.db.execute("DELETE FROM tg_login_tokens WHERE expires_at < ?", (now_ts - 60,))
            await self.db.commit()
        return code

    async def get_tg_login_token(self, code: str) -> dict[str, Any] | None:
        async with self.db.execute("SELECT * FROM tg_login_tokens WHERE code = ?", (code.strip(),)) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        if d["expires_at"] < int(time.time()) and d["status"] == "pending":
            d["status"] = "expired"
        return d

    async def resolve_tg_login_token(self, code: str, user_id: int, *, approved: bool) -> bool:
        status = "approved" if approved else "denied"
        async with self._dbm.write_lock:
            cur = await self.db.execute(
                "UPDATE tg_login_tokens SET status = ?, user_id = ? "
                "WHERE code = ? AND status = 'pending' AND expires_at >= ?",
                (status, int(user_id), code.strip(), int(time.time())),
            )
            await self.db.commit()
        return (cur.rowcount or 0) > 0

    async def consume_tg_login_token(self, code: str) -> int | None:
        async with self._dbm.write_lock:
            async with self.db.execute(
                "SELECT user_id FROM tg_login_tokens WHERE code = ? AND status = 'approved' AND expires_at >= ?",
                (code.strip(), int(time.time())),
            ) as cur:
                row = await cur.fetchone()
            if not row or row["user_id"] is None:
                return None
            await self.db.execute("UPDATE tg_login_tokens SET status = 'used' WHERE code = ?", (code.strip(),))
            await self.db.commit()
            return int(row["user_id"])

    # ── чёрный список компаний (персональный для каждого user_id) ────────────
    async def list_blocked_companies(self, user_id: int | None = None) -> list[dict[str, Any]]:
        uid = self._uid(user_id)
        async with self.db.execute(
            "SELECT rowid, name_norm, display_name, created_at FROM user_blocked_companies "
            "WHERE user_id = ? ORDER BY created_at DESC",
            (uid,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            {
                "id": int(r["rowid"]),
                "name_norm": r["name_norm"],
                "display_name": r["display_name"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    async def get_blocked_company_norms(self, user_id: int | None = None) -> set[str]:
        uid = self._uid(user_id)
        async with self.db.execute(
            "SELECT name_norm FROM user_blocked_companies WHERE user_id = ?", (uid,)
        ) as cur:
            return {r["name_norm"] for r in await cur.fetchall()}

    async def block_company(self, display_name: str, user_id: int | None = None) -> str:
        uid = self._uid(user_id)
        norm = normalize_company(display_name)
        if not norm:
            return ""
        async with self._dbm.write_lock:
            await self.db.execute(
                "INSERT INTO user_blocked_companies(user_id, name_norm, display_name, created_at) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(user_id, name_norm) DO UPDATE SET display_name = excluded.display_name",
                (uid, norm, display_name.strip()[:100], _now()),
            )
            await self.db.commit()
        return norm

    async def unblock_company(self, name_or_norm: str, user_id: int | None = None) -> bool:
        uid = self._uid(user_id)
        norm = normalize_company(name_or_norm)
        async with self._dbm.write_lock:
            cur = await self.db.execute(
                "DELETE FROM user_blocked_companies WHERE user_id = ? AND (name_norm = ? OR name_norm = ?)",
                (uid, name_or_norm, norm),
            )
            await self.db.commit()
        return (cur.rowcount or 0) > 0

    async def unblock_company_by_id(self, row_id: int, user_id: int | None = None) -> bool:
        uid = self._uid(user_id)
        async with self._dbm.write_lock:
            cur = await self.db.execute(
                "DELETE FROM user_blocked_companies WHERE user_id = ? AND rowid = ?",
                (uid, int(row_id)),
            )
            await self.db.commit()
        return (cur.rowcount or 0) > 0

    # ── дедупликация, первый прогон (seed) и кэш вакансий ────────────────────
    async def _is_source_seeded(self, source: str, user_id: int) -> bool:
        user = await self.get_user(user_id)
        if not user:
            return False
        seeded = set(user["settings"].get("seeded_sources") or [])
        if source in seeded:
            return True
        async with self.db.execute(
            """
            SELECT 1 FROM user_vacancies uv
            JOIN seen s ON s.key = uv.vacancy_key
            WHERE uv.user_id = ? AND s.source = ? LIMIT 1
            """,
            (user_id, source),
        ) as cur:
            row = await cur.fetchone()
        if row is not None:
            await self._mark_source_seeded(source, user_id)
            return True
        return False

    async def _mark_source_seeded(self, source: str, user_id: int) -> None:
        user = await self.get_user(user_id)
        if not user:
            return
        profile = dict(user["settings"])
        seeded = list(dict.fromkeys([*(profile.get("seeded_sources") or []), source]))
        profile["seeded_sources"] = seeded
        async with self._dbm.write_lock:
            await self.db.execute(
                "UPDATE users SET settings_json = ? WHERE id = ?",
                (json.dumps(profile, ensure_ascii=False), user_id),
            )
            await self.db.commit()

    def _vacancy_insert_tuple(self, v: Vacancy, notified: int, now: str, cfg: Settings) -> tuple[Any, ...]:
        sal_val = salary_uah(v.salary, cfg) or 0.0
        return (
            v.dedup_id,
            v.content_hash,
            v.source,
            v.title,
            now,
            notified,
            v.url,
            v.company,
            v.city,
            v.salary,
            sal_val,
            v.employment,
            v.published,
            v.description,
            1 if v.remote else 0,
            v.cross_hash,
        )

    async def upsert_vacancies(self, vacs: list[Vacancy], cfg: Settings | None = None) -> None:
        """Сохраняет свежие вакансии в общий кэш `seen` (без привязки к пользователю)."""
        if not vacs:
            return
        target_cfg = cfg or default_settings
        now = _now()
        rows = [self._vacancy_insert_tuple(v, 2, now, target_cfg) for v in vacs]
        sql = """
            INSERT OR IGNORE INTO seen(
                key, hash, source, title, first_seen, notified,
                url, company, city, salary, salary_sort, employment, published, description, remote, cross_hash
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        async with self._dbm.write_lock:
            await self.db.executemany(sql, rows)
            await self.db.commit()

    async def filter_new(
        self,
        vacs: list[Vacancy],
        source: str | None = None,
        *,
        cross_source_dedup: bool | None = None,
        cfg: Settings | None = None,
        user_id: int | None = None,
    ) -> tuple[bool, list[Vacancy]]:
        uid = self._uid(user_id)
        target_cfg = cfg or default_settings
        src = source or (vacs[0].source if vacs else "")
        if not src:
            return False, []

        use_cross = target_cfg.cross_source_dedup if cross_source_dedup is None else cross_source_dedup
        already_seeded = await self._is_source_seeded(src, uid)
        now = _now()

        if vacs:
            await self.upsert_vacancies(vacs, target_cfg)

        uv_sql = """
            INSERT OR IGNORE INTO user_vacancies(
                user_id, vacancy_key, notified, saved, hidden, stage, note, first_seen, updated_at
            ) VALUES(?, ?, ?, 0, 0, '', '', ?, '')
        """

        if not already_seeded:
            if vacs:
                uv_rows = [(uid, v.dedup_id, 2, now) for v in vacs]
                async with self._dbm.write_lock:
                    await self.db.executemany(uv_sql, uv_rows)
                    await self.db.commit()
            await self._mark_source_seeded(src, uid)
            return True, []

        if not vacs:
            return False, []

        known_keys: set[str] = set()
        known_hashes: set[str] = set()
        known_cross: set[str] = set()

        chunk_size = 200
        for idx in range(0, len(vacs), chunk_size):
            chunk = vacs[idx : idx + chunk_size]
            keys = [v.dedup_id for v in chunk]
            hashes = [v.content_hash for v in chunk]
            async with self.db.execute(
                f"""
                SELECT s.key, s.hash FROM user_vacancies uv
                JOIN seen s ON s.key = uv.vacancy_key
                WHERE uv.user_id = ? AND s.source = ?
                  AND (s.key IN ({_placeholders(keys)}) OR s.hash IN ({_placeholders(hashes)}))
                """,
                (uid, src, *keys, *hashes),
            ) as cur:
                for r in await cur.fetchall():
                    known_keys.add(r["key"])
                    known_hashes.add(r["hash"])

            if use_cross:
                cross_vals = list({v.cross_hash for v in chunk if v.cross_hash})
                if cross_vals:
                    async with self.db.execute(
                        f"""
                        SELECT s.cross_hash FROM user_vacancies uv
                        JOIN seen s ON s.key = uv.vacancy_key
                        WHERE uv.user_id = ? AND s.cross_hash IN ({_placeholders(cross_vals)})
                        """,
                        (uid, *cross_vals),
                    ) as cur:
                        for r in await cur.fetchall():
                            if r["cross_hash"]:
                                known_cross.add(r["cross_hash"])

        fresh: list[Vacancy] = []
        batch_keys: set[str] = set()
        batch_hashes: set[str] = set()
        batch_cross: set[str] = set()
        for v in vacs:
            if (
                v.dedup_id in known_keys
                or v.content_hash in known_hashes
                or v.dedup_id in batch_keys
                or v.content_hash in batch_hashes
            ):
                continue
            if use_cross and v.cross_hash and (v.cross_hash in known_cross or v.cross_hash in batch_cross):
                continue
            batch_keys.add(v.dedup_id)
            batch_hashes.add(v.content_hash)
            if v.cross_hash:
                batch_cross.add(v.cross_hash)
            fresh.append(v)

        if fresh:
            uv_rows = [(uid, v.dedup_id, 0, now) for v in fresh]
            async with self._dbm.write_lock:
                await self.db.executemany(uv_sql, uv_rows)
                await self.db.commit()
        return False, fresh

    async def mark_sent(self, keys: list[str], user_id: int | None = None) -> None:
        if not keys:
            return
        uid = self._uid(user_id)
        async with self._dbm.write_lock:
            await self.db.execute(
                f"UPDATE user_vacancies SET notified = 1 WHERE user_id = ? AND vacancy_key IN ({_placeholders(keys)})",
                (uid, *keys),
            )
            await self.db.commit()

    async def mark_skipped(self, keys: list[str], user_id: int | None = None) -> None:
        if not keys:
            return
        uid = self._uid(user_id)
        async with self._dbm.write_lock:
            await self.db.execute(
                f"UPDATE user_vacancies SET notified = 2 WHERE user_id = ? AND notified = 0 "
                f"AND vacancy_key IN ({_placeholders(keys)})",
                (uid, *keys),
            )
            await self.db.commit()

    async def mark_all_pending_seen(self, user_id: int | None = None) -> int:
        uid = self._uid(user_id)
        async with self._dbm.write_lock:
            cur = await self.db.execute(
                "UPDATE user_vacancies SET notified = 2 WHERE user_id = ? AND notified = 0",
                (uid,),
            )
            await self.db.commit()
        return cur.rowcount or 0

    async def get_pending(self, limit: int = 10, user_id: int | None = None) -> list[Vacancy]:
        uid = self._uid(user_id)
        async with self.db.execute(
            """
            SELECT s.*, uv.notified, uv.saved, uv.hidden, uv.stage, uv.note, uv.first_seen, uv.updated_at
            FROM user_vacancies uv
            JOIN seen s ON s.key = uv.vacancy_key
            WHERE uv.user_id = ? AND uv.notified = 0 AND uv.hidden = 0
            ORDER BY uv.first_seen DESC LIMIT ?
            """,
            (uid, limit),
        ) as cur:
            return [_row_to_vacancy(r) for r in await cur.fetchall()]

    async def count_pending(self, user_id: int | None = None) -> int:
        uid = self._uid(user_id)
        async with self.db.execute(
            "SELECT COUNT(*) AS n FROM user_vacancies WHERE user_id = ? AND notified = 0 AND hidden = 0",
            (uid,),
        ) as cur:
            row = await cur.fetchone()
        return int(row["n"]) if row else 0

    async def forget(self, keys: list[str], user_id: int | None = None) -> None:
        if not keys:
            return
        uid = self._uid(user_id)
        async with self._dbm.write_lock:
            await self.db.execute(
                f"DELETE FROM user_vacancies WHERE user_id = ? AND notified = 0 "
                f"AND vacancy_key IN ({_placeholders(keys)})",
                (uid, *keys),
            )
            await self.db.commit()

    async def prune_old_seen(self, days: int = 90) -> int:
        """Удаляет устаревшие записи без избранного и CRM-статуса, затем чистит сирот из кэша `seen`."""
        cutoff = (datetime.now() - timedelta(days=max(7, days))).strftime("%Y-%m-%d %H:%M:%S")
        async with self._dbm.write_lock:
            cur = await self.db.execute(
                """
                DELETE FROM user_vacancies
                WHERE saved = 0 AND stage = ''
                  AND (
                    first_seen < ?
                    OR vacancy_key IN (SELECT key FROM seen WHERE first_seen < ?)
                  )
                """,
                (cutoff, cutoff),
            )
            pruned = cur.rowcount or 0
            await self.db.execute(
                "DELETE FROM seen WHERE key NOT IN (SELECT vacancy_key FROM user_vacancies) AND first_seen < ?",
                (cutoff,),
            )
            await self.db.commit()
        return pruned

    # ── карточки, избранное, скрытые, мини-CRM (персонально по user_id) ──────
    async def get_vacancy(self, key: str, user_id: int | None = None) -> dict[str, Any] | None:
        uid = self._uid(user_id)
        async with self.db.execute(
            """
            SELECT s.key, s.source, s.title, s.url, s.company, s.city, s.salary, s.salary_sort,
                   s.employment, s.published, s.description, s.remote,
                   COALESCE(uv.first_seen, s.first_seen) AS first_seen,
                   COALESCE(uv.notified, 2) AS notified,
                   COALESCE(uv.saved, 0) AS saved,
                   COALESCE(uv.hidden, 0) AS hidden,
                   COALESCE(uv.stage, '') AS stage,
                   COALESCE(uv.note, '') AS note,
                   COALESCE(uv.updated_at, '') AS updated_at
            FROM seen s
            LEFT JOIN user_vacancies uv ON uv.vacancy_key = s.key AND uv.user_id = ?
            WHERE s.key = ?
            """,
            (uid, key),
        ) as cur:
            row = await cur.fetchone()
        return _row_to_dict(row) if row else None

    async def _ensure_uv_row(self, uid: int, key: str) -> bool:
        async with self.db.execute("SELECT 1 FROM seen WHERE key = ?", (key,)) as cur:
            if await cur.fetchone() is None:
                return False
        await self.db.execute(
            "INSERT OR IGNORE INTO user_vacancies(user_id, vacancy_key, notified, saved, hidden, stage, note, first_seen, updated_at) "
            "VALUES(?, ?, 2, 0, 0, '', '', ?, '')",
            (uid, key, _now()),
        )
        return True

    async def toggle_saved(self, key: str, user_id: int | None = None) -> bool | None:
        uid = self._uid(user_id)
        row = await self.get_vacancy(key, uid)
        if not row:
            return None
        new_val = 0 if row["saved"] else 1
        async with self._dbm.write_lock:
            if not await self._ensure_uv_row(uid, key):
                return None
            await self.db.execute(
                "UPDATE user_vacancies SET saved = ? WHERE user_id = ? AND vacancy_key = ?",
                (new_val, uid, key),
            )
            await self.db.commit()
        return bool(new_val)

    async def set_hidden(self, key: str, hidden: bool = True, user_id: int | None = None) -> bool:
        uid = self._uid(user_id)
        async with self._dbm.write_lock:
            if not await self._ensure_uv_row(uid, key):
                return False
            cur = await self.db.execute(
                "UPDATE user_vacancies SET hidden = ? WHERE user_id = ? AND vacancy_key = ?",
                (1 if hidden else 0, uid, key),
            )
            await self.db.commit()
        return (cur.rowcount or 0) > 0

    async def list_saved(self, limit: int = 50, offset: int = 0, user_id: int | None = None) -> list[dict[str, Any]]:
        uid = self._uid(user_id)
        async with self.db.execute(
            """
            SELECT s.key, s.source, s.title, s.url, s.company, s.city, s.salary, s.salary_sort,
                   s.employment, s.published, s.description, s.remote,
                   uv.first_seen, uv.notified, uv.saved, uv.hidden, uv.stage, uv.note, uv.updated_at
            FROM user_vacancies uv
            JOIN seen s ON s.key = uv.vacancy_key
            WHERE uv.user_id = ? AND uv.saved = 1
            ORDER BY uv.first_seen DESC LIMIT ? OFFSET ?
            """,
            (uid, limit, offset),
        ) as cur:
            return [_row_to_dict(r) for r in await cur.fetchall()]

    async def count_saved(self, user_id: int | None = None) -> int:
        uid = self._uid(user_id)
        async with self.db.execute(
            "SELECT COUNT(*) AS n FROM user_vacancies WHERE user_id = ? AND saved = 1", (uid,)
        ) as cur:
            row = await cur.fetchone()
        return int(row["n"]) if row else 0

    async def update_crm(
        self,
        key: str,
        *,
        stage: str | None = None,
        note: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any] | None:
        uid = self._uid(user_id)
        row = await self.get_vacancy(key, uid)
        if not row:
            return None
        new_stage = row["stage"] if stage is None else (stage if stage in CRM_STAGES else row["stage"])
        new_note = row["note"] if note is None else str(note).strip()[:1000]
        async with self._dbm.write_lock:
            if not await self._ensure_uv_row(uid, key):
                return None
            await self.db.execute(
                "UPDATE user_vacancies SET stage = ?, note = ?, updated_at = ? WHERE user_id = ? AND vacancy_key = ?",
                (new_stage, new_note, _now(), uid, key),
            )
            await self.db.commit()
        return await self.get_vacancy(key, uid)

    async def list_crm(
        self,
        *,
        stage: str = "",
        limit: int = 50,
        offset: int = 0,
        user_id: int | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        return await self.list_vacancies(tab="crm", stage=stage, limit=limit, offset=offset, user_id=user_id)

    async def crm_counts(self, user_id: int | None = None) -> dict[str, int]:
        uid = self._uid(user_id)
        async with self.db.execute(
            "SELECT stage, COUNT(*) AS n FROM user_vacancies WHERE user_id = ? AND stage != '' GROUP BY stage",
            (uid,),
        ) as cur:
            rows = await cur.fetchall()
        counts = {"applied": 0, "interview": 0, "offer": 0, "rejected": 0}
        for r in rows:
            if r["stage"] in counts:
                counts[r["stage"]] = int(r["n"])
        counts["total"] = sum(counts.values())
        return counts

    async def list_vacancies(
        self,
        *,
        tab: str = "all",
        source: str = "",
        q: str = "",
        stage: str = "",
        remote_only: bool = False,
        with_salary: bool = False,
        sort: str = "newest",
        limit: int = 60,
        offset: int = 0,
        user_id: int | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        uid = self._uid(user_id)
        where: list[str] = ["uv.user_id = ?"]
        params: list[Any] = [uid]

        if tab == "saved":
            where.append("uv.saved = 1")
        elif tab == "hidden":
            where.append("uv.hidden = 1")
        elif tab == "sent":
            where.append("uv.notified = 1 AND uv.hidden = 0")
        elif tab == "pending":
            where.append("uv.notified = 0 AND uv.hidden = 0")
        elif tab == "crm":
            if stage and stage in CRM_STAGES:
                where.append("uv.stage = ?")
                params.append(stage)
            else:
                where.append("uv.stage != ''")
        else:
            where.append("uv.hidden = 0")

        if source:
            where.append("s.source = ?")
            params.append(source)
        if remote_only:
            where.append("s.remote = 1")
        if with_salary:
            where.append("s.salary != ''")

        clause = " WHERE " + " AND ".join(where)
        if sort == "salary_desc":
            order = "s.salary_sort DESC, uv.first_seen DESC"
        elif sort == "salary_asc":
            order = "CASE WHEN s.salary_sort > 0 THEN 0 ELSE 1 END ASC, s.salary_sort ASC, uv.first_seen DESC"
        elif tab == "crm":
            order = "CASE WHEN uv.updated_at != '' THEN uv.updated_at ELSE uv.first_seen END DESC"
        else:
            order = "uv.first_seen DESC"

        select_cols = (
            "s.key, s.source, s.title, s.url, s.company, s.city, s.salary, s.salary_sort, "
            "s.employment, s.published, s.description, s.remote, "
            "uv.first_seen, uv.notified, uv.saved, uv.hidden, uv.stage, uv.note, uv.updated_at"
        )
        base_from = "FROM user_vacancies uv JOIN seen s ON s.key = uv.vacancy_key"

        if q.strip():
            async with self.db.execute(
                f"SELECT {select_cols} {base_from}{clause} ORDER BY {order}", params
            ) as cur:
                all_rows = await cur.fetchall()
            matched = [r for r in all_rows if _query_matches(r, q)]
            total = len(matched)
            page_rows = matched[offset : offset + limit]
            return [_row_to_dict(r) for r in page_rows], total

        async with self.db.execute(f"SELECT COUNT(*) AS n {base_from}{clause}", params) as cur:
            total = int((await cur.fetchone())["n"])

        async with self.db.execute(
            f"SELECT {select_cols} {base_from}{clause} ORDER BY {order} LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_dict(r) for r in rows], total

    # ── аналитика и сводки (персонально по user_id) ──────────────────────────
    async def counts_today(self, user_id: int | None = None) -> tuple[int, dict[str, int]]:
        uid = self._uid(user_id)
        today = datetime.now().strftime("%Y-%m-%d")
        async with self.db.execute(
            """
            SELECT s.source, COUNT(*) AS n FROM user_vacancies uv
            JOIN seen s ON s.key = uv.vacancy_key
            WHERE uv.user_id = ? AND uv.notified = 1 AND uv.first_seen LIKE ?
            GROUP BY s.source
            """,
            (uid, today + "%"),
        ) as cur:
            rows = await cur.fetchall()
        per_source = {r["source"]: int(r["n"]) for r in rows}
        return sum(per_source.values()), per_source

    async def dashboard_stats(self, user_id: int | None = None) -> dict[str, Any]:
        uid = self._uid(user_id)
        today_total, today_per_source = await self.counts_today(uid)
        async with self.db.execute(
            """
            SELECT s.source, COUNT(*) AS n FROM user_vacancies uv
            JOIN seen s ON s.key = uv.vacancy_key
            WHERE uv.user_id = ? AND uv.hidden = 0
            GROUP BY s.source
            """,
            (uid,),
        ) as cur:
            by_source = {r["source"]: int(r["n"]) for r in await cur.fetchall()}

        saved_count = await self.count_saved(uid)
        pending_count = await self.count_pending(uid)
        blocked_count = len(await self.get_blocked_company_norms(uid))
        crm = await self.crm_counts(uid)

        days: list[dict[str, Any]] = []
        base_date = datetime.now().date()
        for delta in range(6, -1, -1):
            d = (base_date - timedelta(days=delta)).strftime("%Y-%m-%d")
            async with self.db.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN notified = 1 THEN 1 ELSE 0 END) AS sent "
                "FROM user_vacancies WHERE user_id = ? AND first_seen LIKE ?",
                (uid, d + "%"),
            ) as cur:
                row = await cur.fetchone()
            days.append(
                {
                    "date": d,
                    "label": d[5:],
                    "total": int(row["total"] or 0),
                    "sent": int(row["sent"] or 0),
                }
            )

        return {
            "total": sum(by_source.values()),
            "today_sent": today_total,
            "today_by_source": today_per_source,
            "by_source": by_source,
            "saved": saved_count,
            "pending": pending_count,
            "blocked_companies": blocked_count,
            "crm": crm,
            "days": days,
        }

    async def market_analytics(
        self,
        *,
        user_id: int | None = None,
        cfg: Settings | None = None,
        exclude_military: bool = False,
        exclude_medical: bool = False,
        source: str = "",
        include_hidden: bool = False,
    ) -> dict[str, Any]:
        """Возвращает детальную рыночную аналитику (зарплаты, сферы, топы) по базе пользователя."""
        uid = self._uid(user_id)
        where = "uv.user_id = ?" + ("" if include_hidden else " AND uv.hidden = 0")
        async with self.db.execute(
            f"""
            SELECT s.key, s.source, s.title, s.url, s.company, s.city, s.salary, s.salary_sort,
                   s.employment, s.published, s.description, s.remote,
                   uv.first_seen, uv.notified, uv.saved, uv.hidden, uv.stage, uv.note, uv.updated_at
            FROM user_vacancies uv
            JOIN seen s ON s.key = uv.vacancy_key
            WHERE {where}
            ORDER BY uv.first_seen DESC
            """,
            (uid,),
        ) as cur:
            rows = [_row_to_dict(r) for r in await cur.fetchall()]
        return compute_market_analytics(
            rows,
            cfg or default_settings,
            exclude_military=exclude_military,
            exclude_medical=exclude_medical,
            source=source,
        )
