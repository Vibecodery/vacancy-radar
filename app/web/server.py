"""Мультипользовательский HTTP-сервер Web-дашборда и Telegram Mini App.

Поддерживает:
- Автоматический беспарольный вход внутри Telegram Mini App (HMAC-SHA256 initData).
- Вход в 1 тап «✈️ Войти через Telegram» из внешнего браузера (через бота + HttpOnly cookie).
- Резервный вход по логину и паролю + регистрацию по инвайту или заявке админу.
- Полную изоляцию данных каждого аккаунта и админ-панель управления пользователями.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
import csv
import hmac
import io
import json
import logging
from pathlib import Path
from typing import Any
import webbrowser

from aiohttp import web

from app.config import CRM_STAGES, is_quiet_now
from app.core.engine import MonitoringEngine
from app.web.auth import is_direct_local_request, verify_telegram_init_data

log = logging.getLogger("vacancy.web")

STATIC_DIR = Path(__file__).resolve().parent / "static"
SESSION_COOKIE = "vr_session"

PendingUserHook = Callable[[dict[str, Any], str], Awaitable[None]]
ApprovedUserHook = Callable[[dict[str, Any]], Awaitable[None]]


def _public_user_dict(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(user["id"]),
        "telegram_id": user.get("telegram_id"),
        "username": user.get("username") or "",
        "display_name": user.get("display_name") or "",
        "has_password": bool(user.get("has_password")),
        "role": user.get("role") or "user",
        "status": user.get("status") or "pending",
        "paused": bool(user.get("paused")),
        "created_at": user.get("created_at") or "",
        "cities": list((user.get("settings") or {}).get("cities") or []),
    }


def _set_session_cookie(resp: web.StreamResponse, request: web.Request, raw_token: str) -> None:
    is_https = (
        request.scheme == "https"
        or (request.headers.get("X-Forwarded-Proto") or "").casefold() == "https"
        or bool(request.headers.get("Cf-Visitor"))
    )
    resp.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=30 * 86400,
        httponly=True,
        samesite="Lax",
        secure=is_https,
        path="/",
    )


class WebDashboard:
    """Мультипользовательский Web-дашборд и Telegram Mini App поверх MonitoringEngine."""

    def __init__(
        self,
        engine: MonitoringEngine,
        *,
        bot_username: str = "",
        on_pending_user: PendingUserHook | None = None,
        on_user_approved: ApprovedUserHook | None = None,
    ) -> None:
        self.engine = engine
        self.bot_username = bot_username
        self.on_pending_user = on_pending_user
        self.on_user_approved = on_user_approved
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._sse_clients: set[web.StreamResponse] = set()
        self._closing = False

    @property
    def storage(self):
        return self.engine.storage

    @property
    def cfg(self):
        return self.engine.cfg

    async def _resolve_user(self, request: web.Request) -> tuple[dict[str, Any] | None, str]:
        """Определяет текущего пользователя запроса (Mini App initData -> cookie -> local WEB_TOKEN)."""
        # 1. Telegram Mini App: криптографическая проверка подписи initData
        init_data = (
            request.headers.get("X-Telegram-Init-Data")
            or request.query.get("initData")
            or ""
        ).strip()
        if init_data and self.cfg.bot_token:
            tg_user = verify_telegram_init_data(init_data, self.cfg.bot_token, owner_chat_id=0)
            if tg_user is None:
                return None, "invalid_init_data"
            tg_uid = int(tg_user.get("id") or 0)
            if not tg_uid:
                return None, "invalid_init_data"
            user = await self.storage.get_user_by_telegram(tg_uid)
            if user is None:
                return None, "unregistered"
            if user["status"] != "active":
                return None, str(user["status"])
            return user, "telegram_miniapp"

        # 2. Персональная HttpOnly cookie-сессия браузера (вход через Telegram или логин/пароль)
        cookie_tok = (request.cookies.get(SESSION_COOKIE) or "").strip()
        if cookie_tok:
            user = await self.storage.get_user_by_session(cookie_tok)
            if user is not None:
                if user["status"] != "active":
                    return None, str(user["status"])
                return user, "session"

        # 3. Прямой локальный запрос с этого ПК (127.0.0.1 БЕЗ Cloudflare/прокси-заголовков):
        #    Внешние ссылки со старым WEB_TOKEN больше НЕ работают — только персональные аккаунты!
        if is_direct_local_request(request):
            expected = self.cfg.web_token
            if expected:
                bearer = request.headers.get("Authorization", "")
                if bearer.startswith("Bearer "):
                    candidate = bearer[7:].strip()
                else:
                    candidate = (
                        request.headers.get("X-Web-Token")
                        or request.query.get("token")
                        or ""
                    ).strip()
                if candidate and hmac.compare_digest(candidate, expected):
                    admin = await self.storage.get_admin_user()
                    if admin:
                        return admin, "local_token"
                return None, "unauthorized"
            # Без WEB_TOKEN прямой локальный доступ (например web_server.py) пускает админа
            admin = await self.storage.get_admin_user()
            if admin:
                return admin, "local_direct"

        return None, "unauthorized"

    @web.middleware
    async def _security_middleware(self, request: web.Request, handler) -> web.StreamResponse:
        path = request.path
        is_public_auth = path in (
            "/api/auth/me",
            "/api/auth/login",
            "/api/auth/register",
            "/api/auth/logout",
            "/api/auth/tg/start",
            "/api/auth/tg/poll",
        )
        if path.startswith("/api/") and not is_public_auth:
            user, reason = await self._resolve_user(request)
            if user is None:
                status = 403 if reason in ("pending", "banned", "unregistered") else 401
                err_map = {
                    "pending": "Ваша заявка ещё на рассмотрении у администратора.",
                    "banned": "Доступ к вашему аккаунту ограничен администратором.",
                    "unregistered": "Аккаунт не найден. Нажмите /start в боте или зарегистрируйтесь по инвайту.",
                }
                return web.json_response(
                    {"ok": False, "error": err_map.get(reason, "Unauthorized"), "reason": reason},
                    status=status,
                )
            if path.startswith("/api/admin/") and user["role"] != "admin":
                return web.json_response({"ok": False, "error": "Admin access required"}, status=403)
            request["user"] = user
            request["auth_mode"] = reason

        resp = await handler(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org;",
        )
        return resp

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[self._security_middleware])
        app.router.add_get("/", self.handle_index)
        app.router.add_static("/static/", path=STATIC_DIR, show_index=False)

        # Публичные эндпоинты авторизации
        app.router.add_get("/api/auth/me", self.handle_auth_me)
        app.router.add_post("/api/auth/login", self.handle_auth_login)
        app.router.add_post("/api/auth/register", self.handle_auth_register)
        app.router.add_post("/api/auth/logout", self.handle_auth_logout)
        app.router.add_post("/api/auth/tg/start", self.handle_auth_tg_start)
        app.router.add_get("/api/auth/tg/poll", self.handle_auth_tg_poll)
        app.router.add_post("/api/auth/credentials", self.handle_auth_credentials)

        # Персональные эндпоинты пользователя
        app.router.add_get("/api/state", self.handle_state)
        app.router.add_get("/api/analytics", self.handle_analytics)
        app.router.add_get("/api/events", self.handle_sse)
        app.router.add_get("/api/vacancies", self.handle_vacancies)
        app.router.add_get("/api/export.csv", self.handle_export_csv)
        app.router.add_post("/api/check", self.handle_check)
        app.router.add_post("/api/pause", self.handle_pause)
        app.router.add_post("/api/settings", self.handle_save_settings)
        app.router.add_post("/api/vacancies/{key:.+}/save", self.handle_toggle_save)
        app.router.add_post("/api/vacancies/{key:.+}/hide", self.handle_set_hide)
        app.router.add_post("/api/vacancies/{key:.+}/crm", self.handle_update_crm)
        app.router.add_post("/api/blacklist", self.handle_add_blacklist)
        app.router.add_delete("/api/blacklist", self.handle_del_blacklist)
        app.router.add_post("/api/queue/clear", self.handle_clear_queue)

        # Админка (только role='admin')
        app.router.add_get("/api/admin/overview", self.handle_admin_overview)
        app.router.add_post("/api/admin/invites", self.handle_admin_create_invite)
        app.router.add_delete("/api/admin/invites/{code}", self.handle_admin_revoke_invite)
        app.router.add_post("/api/admin/users/{uid}", self.handle_admin_update_user)
        app.router.add_delete("/api/admin/users/{uid}", self.handle_admin_delete_user)
        return app

    async def start(self, host: str, port: int, *, open_browser: bool = False) -> None:
        self._closing = False
        app = self.build_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=host, port=port)
        await self._site.start()
        url = f"http://{host}:{port}"
        log.info("Web-дашборд запущен: %s", url)
        if open_browser:
            with suppress(Exception):
                webbrowser.open(url)

    async def stop(self) -> None:
        self._closing = True
        self.engine.events.emit("shutdown", {})
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    # ── Статика и Auth API ───────────────────────────────────────────────────
    async def handle_index(self, request: web.Request) -> web.StreamResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return web.Response(text="static/index.html not found", status=500)
        return web.FileResponse(index_file)

    async def handle_auth_me(self, request: web.Request) -> web.Response:
        user, reason = await self._resolve_user(request)
        return web.json_response(
            {
                "authenticated": user is not None,
                "user": _public_user_dict(user) if user else None,
                "auth_mode": reason,
                "bot_username": self.bot_username,
                "has_tg_login": bool(self.bot_username),
            }
        )

    async def handle_auth_login(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        user = await self.storage.authenticate_password(username, password)
        if user is None:
            return web.json_response({"ok": False, "error": "Неверный логин или пароль"}, status=401)
        if user["status"] == "pending":
            return web.json_response({"ok": False, "error": "Заявка ещё ждёт одобрения администратора"}, status=403)
        if user["status"] != "active":
            return web.json_response({"ok": False, "error": "Аккаунт заблокирован"}, status=403)

        token = await self.storage.create_session(int(user["id"]))
        resp = web.json_response({"ok": True, "user": _public_user_dict(user)})
        _set_session_cookie(resp, request, token)
        return resp

    async def handle_auth_register(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        display_name = str(body.get("display_name") or "").strip() or username
        invite_code = str(body.get("invite_code") or "").strip().upper()

        if await self.storage.get_user_by_username(username):
            return web.json_response({"ok": False, "error": "Этот логин уже занят"}, status=409)

        status = "pending"
        if invite_code:
            if not await self.storage.consume_invite(invite_code):
                return web.json_response({"ok": False, "error": "Инвайт-код недействителен или уже использован"}, status=400)
            status = "active"

        try:
            user = await self.storage.create_user(
                username=username,
                password=password,
                display_name=display_name,
                role="user",
                status=status,
            )
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        if status == "pending":
            if self.on_pending_user is not None:
                await self.on_pending_user(user, "регистрация в браузере")
            return web.json_response(
                {
                    "ok": True,
                    "pending": True,
                    "message": "Заявка отправлена администратору. После одобрения вы сможете войти.",
                }
            )

        token = await self.storage.create_session(int(user["id"]))
        resp = web.json_response({"ok": True, "pending": False, "user": _public_user_dict(user)})
        _set_session_cookie(resp, request, token)
        return resp

    async def handle_auth_logout(self, request: web.Request) -> web.Response:
        tok = request.cookies.get(SESSION_COOKIE) or ""
        if tok:
            await self.storage.delete_session(tok)
        resp = web.json_response({"ok": True})
        resp.del_cookie(SESSION_COOKIE, path="/")
        return resp

    async def handle_auth_tg_start(self, request: web.Request) -> web.Response:
        if not self.bot_username:
            return web.json_response(
                {"ok": False, "error": "Telegram-бот сейчас не подключён (входите по логину и паролю)"},
                status=503,
            )
        code = await self.storage.create_tg_login_token(ttl_sec=300)
        deep_link = f"https://t.me/{self.bot_username}?start=login_{code}"
        return web.json_response({"ok": True, "code": code, "deep_link": deep_link, "bot_username": self.bot_username})

    async def handle_auth_tg_poll(self, request: web.Request) -> web.Response:
        code = (request.query.get("code") or "").strip()
        if not code:
            return web.json_response({"ok": False, "status": "invalid"}, status=400)
        tok = await self.storage.get_tg_login_token(code)
        if not tok:
            return web.json_response({"ok": True, "status": "expired"})
        st = tok["status"]
        if st != "approved":
            return web.json_response({"ok": True, "status": st})

        uid = await self.storage.consume_tg_login_token(code)
        if uid is None:
            return web.json_response({"ok": True, "status": "used"})
        user = await self.storage.get_user(uid)
        if not user or user["status"] != "active":
            return web.json_response({"ok": False, "status": "denied", "error": "Аккаунт не активен"}, status=403)

        session_tok = await self.storage.create_session(uid)
        resp = web.json_response({"ok": True, "status": "approved", "user": _public_user_dict(user)})
        _set_session_cookie(resp, request, session_tok)
        return resp

    async def handle_auth_credentials(self, request: web.Request) -> web.Response:
        user = request["user"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        try:
            updated = await self.storage.set_user_credentials(int(user["id"]), username, password)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        return web.json_response({"ok": True, "user": _public_user_dict(updated)})

    # ── SSE живые события (только для текущего user_id) ──────────────────────
    async def handle_sse(self, request: web.Request) -> web.StreamResponse:
        uid = int(request["user"]["id"])
        resp = web.StreamResponse(
            status=200,
            reason="OK",
            headers={
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
        await resp.prepare(request)
        queue = self.engine.events.subscribe()
        self._sse_clients.add(resp)
        try:
            await resp.write(b'data: {"type":"connected"}\n\n')
            while not self._closing:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=25.0)
                    if event.get("type") == "shutdown":
                        break
                    ev_uid = event.get("user_id")
                    if ev_uid is not None and int(ev_uid) != uid:
                        continue
                    payload = f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
                    await resp.write(payload)
                except asyncio.TimeoutError:
                    try:
                        await resp.write(b": keepalive\n\n")
                    except (ConnectionResetError, RuntimeError, OSError):
                        break
                except (ConnectionResetError, RuntimeError, OSError):
                    break
        finally:
            self.engine.events.unsubscribe(queue)
            self._sse_clients.discard(resp)
            with suppress(Exception):
                await resp.write_eof()
        return resp

    # ── Персональное REST API ────────────────────────────────────────────────
    async def handle_state(self, request: web.Request) -> web.Response:
        user = request["user"]
        uid = int(user["id"])
        u_cfg = self.storage.build_user_settings(user, self.cfg)
        stats = await self.storage.dashboard_stats(uid)
        blocked = await self.storage.list_blocked_companies(uid)
        is_paused = bool(user["paused"]) or (uid == self.storage.admin_user_id and self.engine.paused)
        return web.json_response(
            {
                "user": _public_user_dict(user),
                "auth_mode": request.get("auth_mode", ""),
                "paused": is_paused,
                "quiet_active": is_quiet_now(u_cfg),
                "has_bot": self.engine.has_delivery,
                "checking": self.engine.is_checking,
                "sources": self.engine.sources_snapshot(user_id=uid, user_cfg=u_cfg),
                "stats": stats,
                "settings": u_cfg.to_public_dict(),
                "blocked_companies": blocked,
            }
        )

    async def handle_analytics(self, request: web.Request) -> web.Response:
        user = request["user"]
        uid = int(user["id"])
        u_cfg = self.storage.build_user_settings(user, self.cfg)
        q = request.query
        ex_mil = q.get("exclude_military")
        ex_med = q.get("exclude_medical")
        exclude_military = u_cfg.no_military if ex_mil is None else (ex_mil == "1")
        exclude_medical = u_cfg.no_medical if ex_med is None else (ex_med == "1")
        include_hidden = q.get("include_hidden", "0") == "1"
        source = (q.get("source") or "").strip().casefold()
        data = await self.storage.market_analytics(
            user_id=uid,
            cfg=u_cfg,
            exclude_military=exclude_military,
            exclude_medical=exclude_medical,
            source=source,
            include_hidden=include_hidden,
        )
        return web.json_response(data)

    def _parse_list_query(self, request: web.Request) -> dict:
        q = request.query
        try:
            limit = max(1, min(500, int(q.get("limit", "60"))))
            offset = max(0, int(q.get("offset", "0")))
        except ValueError:
            limit, offset = 60, 0
        sort = q.get("sort", "newest")
        if sort not in ("newest", "salary_desc", "salary_asc"):
            sort = "newest"
        return {
            "tab": q.get("tab", "all"),
            "source": q.get("source", ""),
            "stage": q.get("stage", ""),
            "q": q.get("q", ""),
            "remote_only": q.get("remote", "0") == "1",
            "with_salary": q.get("salary", "0") == "1",
            "sort": sort,
            "limit": limit,
            "offset": offset,
        }

    async def handle_vacancies(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        params = self._parse_list_query(request)
        items, total = await self.storage.list_vacancies(**params, user_id=uid)
        return web.json_response(
            {"items": items, "total": total, "limit": params["limit"], "offset": params["offset"]}
        )

    async def handle_export_csv(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        params = self._parse_list_query(request)
        params["limit"] = 2000
        params["offset"] = 0
        items, _ = await self.storage.list_vacancies(**params, user_id=uid)

        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csv.writer(buf, delimiter=";")
        writer.writerow(
            ["ID", "Сайт", "Должность", "Компания", "Город", "Удалённо", "Зарплата", "Занятость", "Статус CRM", "Заметка", "Опубликовано", "Найдено", "URL"]
        )
        for v in items:
            writer.writerow(
                [
                    v["key"],
                    v["source"],
                    v["title"],
                    v["company"],
                    v["city"],
                    "Да" if v["remote"] else "Нет",
                    v["salary"],
                    v["employment"],
                    v["stage"],
                    v["note"],
                    v["published"],
                    v["first_seen"],
                    v["url"],
                ]
            )
        return web.Response(
            text=buf.getvalue(),
            content_type="text/csv",
            charset="utf-8",
            headers={"Content-Disposition": 'attachment; filename="vacancies_export.csv"'},
        )

    async def handle_check(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        if self.engine.is_checking:
            return web.json_response({"ok": False, "error": "Проверка уже выполняется"}, status=409)
        report = await self.engine.cycle(force=True, only_user_id=uid)
        u_cfg = await self.storage.get_user_settings(uid, self.cfg)
        stats = await self.storage.dashboard_stats(uid)
        return web.json_response(
            {
                "ok": True,
                "summary": report.to_dict(),
                "stats": stats,
                "sources": self.engine.sources_snapshot(user_id=uid, user_cfg=u_cfg),
            }
        )

    async def handle_pause(self, request: web.Request) -> web.Response:
        user = request["user"]
        uid = int(user["id"])
        try:
            body = await request.json()
        except Exception:
            body = {}
        cur_paused = bool(user["paused"]) or (uid == self.storage.admin_user_id and self.engine.paused)
        new_val = bool(body["paused"]) if "paused" in body else (not cur_paused)
        final = await self.engine.set_user_paused(uid, new_val)
        return web.json_response({"ok": True, "paused": final})

    async def handle_save_settings(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "Expected JSON object"}, status=400)

        applied = await self.storage.update_and_save_settings(body, self.cfg, user_id=uid)
        self.engine.events.emit("state_changed", applied, user_id=uid)
        u_cfg = await self.storage.get_user_settings(uid, self.cfg)
        return web.json_response({"ok": True, "settings": u_cfg.to_public_dict()})

    async def handle_toggle_save(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        key = request.match_info["key"]
        saved = await self.storage.toggle_saved(key, user_id=uid)
        if saved is None:
            return web.json_response({"ok": False, "error": "Not found"}, status=404)
        self.engine.events.emit("vacancy_updated", {"key": key, "saved": saved}, user_id=uid)
        return web.json_response({"ok": True, "key": key, "saved": saved})

    async def handle_set_hide(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        key = request.match_info["key"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        hidden = bool(body.get("hidden", True))
        ok = await self.storage.set_hidden(key, hidden, user_id=uid)
        self.engine.events.emit("vacancy_updated", {"key": key, "hidden": hidden}, user_id=uid)
        return web.json_response({"ok": ok, "key": key, "hidden": hidden})

    async def handle_update_crm(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        key = request.match_info["key"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
        stage = body.get("stage") if "stage" in body else None
        if stage is not None and stage not in CRM_STAGES:
            return web.json_response({"ok": False, "error": f"Invalid stage: {stage}"}, status=400)
        note = body.get("note") if "note" in body else None
        updated = await self.storage.update_crm(key, stage=stage, note=note, user_id=uid)
        if updated is None:
            return web.json_response({"ok": False, "error": "Not found"}, status=404)
        self.engine.events.emit("vacancy_updated", {"key": key, "stage": updated["stage"]}, user_id=uid)
        return web.json_response({"ok": True, "item": updated, "crm": await self.storage.crm_counts(uid)})

    async def handle_add_blacklist(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
        company = str(body.get("company") or "").strip()
        if not company:
            return web.json_response({"ok": False, "error": "Company name required"}, status=400)
        norm = await self.storage.block_company(company, user_id=uid)
        self.engine.events.emit("state_changed", {"blacklist": norm}, user_id=uid)
        return web.json_response(
            {"ok": True, "name_norm": norm, "blocked_companies": await self.storage.list_blocked_companies(uid)}
        )

    async def handle_del_blacklist(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        try:
            body = await request.json()
        except Exception:
            body = {}
        name_norm = str(body.get("name_norm") or request.query.get("name_norm") or "").strip()
        if not name_norm:
            return web.json_response({"ok": False, "error": "name_norm required"}, status=400)
        await self.storage.unblock_company(name_norm, user_id=uid)
        self.engine.events.emit("state_changed", {"blacklist": name_norm}, user_id=uid)
        return web.json_response(
            {"ok": True, "blocked_companies": await self.storage.list_blocked_companies(uid)}
        )

    async def handle_clear_queue(self, request: web.Request) -> web.Response:
        uid = int(request["user"]["id"])
        cleared = await self.storage.mark_all_pending_seen(user_id=uid)
        self.engine.events.emit("state_changed", {"queue_cleared": cleared}, user_id=uid)
        return web.json_response({"ok": True, "cleared": cleared})

    # ── Админка API (role == 'admin') ────────────────────────────────────────
    async def handle_admin_overview(self, request: web.Request) -> web.Response:
        users = [_public_user_dict(u) for u in await self.storage.list_users()]
        invites = await self.storage.list_invites()
        for inv in invites:
            inv["tg_link"] = (
                f"https://t.me/{self.bot_username}?start=inv_{inv['code']}" if self.bot_username else ""
            )
        return web.json_response({"ok": True, "users": users, "invites": invites, "bot_username": self.bot_username})

    async def handle_admin_create_invite(self, request: web.Request) -> web.Response:
        admin_id = int(request["user"]["id"])
        try:
            body = await request.json()
        except Exception:
            body = {}
        max_uses = max(1, min(100, int(body.get("max_uses") or 1)))
        inv = await self.storage.create_invite(created_by=admin_id, max_uses=max_uses)
        inv["tg_link"] = f"https://t.me/{self.bot_username}?start=inv_{inv['code']}" if self.bot_username else ""
        return web.json_response({"ok": True, "invite": inv})

    async def handle_admin_revoke_invite(self, request: web.Request) -> web.Response:
        code = request.match_info["code"]
        ok = await self.storage.revoke_invite(code)
        return web.json_response({"ok": ok})

    async def handle_admin_update_user(self, request: web.Request) -> web.Response:
        admin_id = int(request["user"]["id"])
        try:
            target_id = int(request.match_info["uid"])
        except ValueError:
            return web.json_response({"ok": False, "error": "Invalid user id"}, status=400)
        if target_id == admin_id:
            return web.json_response({"ok": False, "error": "Нельзя изменить статус своего админ-аккаунта"}, status=400)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)

        prev = await self.storage.get_user(target_id)
        if not prev:
            return web.json_response({"ok": False, "error": "User not found"}, status=404)

        updated = await self.storage.update_user_meta(
            target_id,
            status=body.get("status"),
            paused=body.get("paused") if "paused" in body else None,
            role=body.get("role"),
        )
        if updated and prev["status"] != "active" and updated["status"] == "active" and self.on_user_approved:
            await self.on_user_approved(updated)
        return web.json_response({"ok": True, "user": _public_user_dict(updated) if updated else None})

    async def handle_admin_delete_user(self, request: web.Request) -> web.Response:
        admin_id = int(request["user"]["id"])
        try:
            target_id = int(request.match_info["uid"])
        except ValueError:
            return web.json_response({"ok": False, "error": "Invalid user id"}, status=400)
        if target_id == admin_id:
            return web.json_response({"ok": False, "error": "Нельзя удалить себя"}, status=400)
        ok = await self.storage.delete_user(target_id)
        return web.json_response({"ok": ok})
