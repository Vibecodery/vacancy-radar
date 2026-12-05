"""Криптографическая проверка Telegram Mini App (initData) и детекция внешнего трафика."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import parse_qsl

from aiohttp import web

from app.core.security import (
    generate_invite_code,
    generate_token,
    hash_password,
    hash_session_token,
    verify_password,
)

__all__ = [
    "generate_invite_code",
    "generate_token",
    "hash_password",
    "hash_session_token",
    "is_direct_local_request",
    "verify_password",
    "verify_telegram_init_data",
]

_PROXY_HEADERS = (
    "Cf-Connecting-Ip",
    "Cf-Ray",
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Real-Ip",
)


def is_direct_local_request(request: web.Request) -> bool:
    """True только для прямого локального подключения с этого ПК (не через туннель/прокси)."""
    remote = (request.remote or "").strip()
    if remote not in ("127.0.0.1", "::1", "localhost"):
        return False
    return not any(request.headers.get(h) for h in _PROXY_HEADERS)


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    owner_chat_id: int = 0,
    max_age_sec: int = 86400,
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """Проверяет подпись Telegram WebApp initData (HMAC-SHA256) и права владельца.

    Возвращает словарь `user` при валидной подписи или None при ошибке.
    """
    raw = (init_data or "").strip()
    token = (bot_token or "").strip()
    if not raw or not token:
        return None

    pairs = parse_qsl(raw, keep_blank_values=True)
    if not pairs:
        return None

    received_hash = ""
    filtered: list[tuple[str, str]] = []
    auth_date_str = ""
    user_raw = ""

    for k, v in pairs:
        if k == "hash":
            received_hash = v
        else:
            filtered.append((k, v))
            if k == "auth_date":
                auth_date_str = v
            elif k == "user":
                user_raw = v

    if not received_hash or not auth_date_str:
        return None

    try:
        auth_date = int(auth_date_str)
    except ValueError:
        return None

    now = time.time() if now_ts is None else float(now_ts)
    if max_age_sec > 0 and (now - auth_date > max_age_sec or auth_date - now > 300):
        return None

    filtered.sort(key=lambda kv: kv[0])
    data_check_string = "\n".join(f"{k}={v}" for k, v in filtered)

    secret_key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        return None

    user: dict[str, Any] = {}
    if user_raw:
        try:
            parsed = json.loads(user_raw)
            if isinstance(parsed, dict):
                user = parsed
        except json.JSONDecodeError:
            return None

    if owner_chat_id:
        try:
            uid = int(user.get("id") or 0)
        except (TypeError, ValueError):
            return None
        if uid != int(owner_chat_id):
            return None

    return user
