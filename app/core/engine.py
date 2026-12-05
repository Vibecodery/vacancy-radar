"""Ядро мониторинга (MonitoringEngine) и шина живых событий (EventBus для SSE).

Поддерживает мультипользовательский режим: собирает уникальные поисковые запросы
всех активных пользователей с дедупликацией HTTP-вызовов, сохраняет вакансии в общий
кэш `seen`, а фильтрацию, дедуп, тихие часы, паузу и доставку ведёт строго персонально
для каждого аккаунта.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
import logging
import random
import time
from typing import Any

from app.config import Settings, is_quiet_now, settings as default_settings
from app.core.filters import allowed, canon_city
from app.core.http import Fetcher
from app.core.models import CycleReport, SourceHealth, Vacancy
from app.parsers import PARSERS, BaseParser
from app.storage import Storage

log = logging.getLogger("vacancy.engine")

DeliverFn = Callable[[Vacancy], Awaitable[bool]]
DeliverToFn = Callable[[int, Vacancy], Awaitable[bool]]
NoticeFn = Callable[[int, int], Awaitable[None]]
NoticeToFn = Callable[[int, int, int], Awaitable[None]]

MAX_FETCH_GROUPS_PER_SOURCE = 12


def _fetch_signature(source: str, cfg: Settings) -> tuple[Any, ...]:
    """Каноническая сигнатура запроса к площадке (чтобы не опрашивать одинаковые города дважды)."""
    return (
        source,
        tuple(sorted(canon_city(c) for c in cfg.cities if c.strip())),
        tuple(sorted(k.casefold().strip() for k in cfg.keywords if k.strip())),
        tuple(sorted(e.casefold().strip() for e in cfg.employment if e.strip())),
        bool(cfg.no_experience),
        bool(cfg.disability),
        bool(cfg.no_cv),
        bool(cfg.students),
        bool(cfg.reservation),
        bool(cfg.no_agencies),
        bool(cfg.has_phone),
        bool(cfg.no_military),
        bool(cfg.strict_salary and cfg.salary_min > 0),
    )


class EventBus:
    """Лёгкая pub/sub шина событий для мгновенного обновления Web-дашборда по SSE."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, *, user_id: int | None = None) -> None:
        if not self._subscribers:
            return
        msg: dict[str, Any] = {"type": event_type, "ts": int(time.time()), "data": payload or {}}
        if user_id is not None:
            msg["user_id"] = int(user_id)
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass


class MonitoringEngine:
    """Мультипользовательский оркестратор парсинга, фильтрации, дедупликации и доставки."""

    def __init__(
        self,
        storage: Storage,
        fetcher: Fetcher,
        cfg: Settings | None = None,
    ) -> None:
        self.storage = storage
        self.fetcher = fetcher
        self.cfg = cfg or default_settings
        self.events = EventBus()
        self.paused: bool = False
        self._user_was_quiet: dict[int, bool] = {}
        self._cycle_lock = asyncio.Lock()
        self._last_prune_ts: float = 0.0

        # Legacy single-user hooks (обратная совместимость тестов)
        self.deliver_vacancy: DeliverFn | None = None
        self.on_overflow: NoticeFn | None = None
        self.on_morning_digest: NoticeFn | None = None

        # Multi-user Telegram delivery hooks (chat_id, ...)
        self.deliver_vacancy_to: DeliverToFn | None = None
        self.on_overflow_to: NoticeToFn | None = None
        self.on_morning_digest_to: NoticeToFn | None = None

        self._user_status: dict[int, dict[str, SourceHealth]] = {}
        self.status: dict[str, SourceHealth] = self._fresh_status_map()

    @staticmethod
    def _fresh_status_map() -> dict[str, SourceHealth]:
        return {p.SOURCE: SourceHealth(source=p.SOURCE, name=p.NAME) for p in PARSERS}

    def status_for(self, user_id: int | None = None) -> dict[str, SourceHealth]:
        uid = self.storage.admin_user_id if user_id is None else int(user_id)
        if uid == self.storage.admin_user_id:
            return self.status
        return self._user_status.setdefault(uid, self._fresh_status_map())

    @property
    def is_checking(self) -> bool:
        return self._cycle_lock.locked()

    def set_paused(self, value: bool) -> None:
        self.paused = bool(value)
        self.events.emit("state_changed", {"paused": self.paused}, user_id=self.storage.admin_user_id)

    async def set_user_paused(self, user_id: int, value: bool) -> bool:
        val = bool(value)
        await self.storage.update_user_meta(user_id, paused=val)
        if user_id == self.storage.admin_user_id:
            self.paused = val
        self.events.emit("state_changed", {"paused": val}, user_id=user_id)
        return val

    def sources_snapshot(
        self,
        *,
        user_id: int | None = None,
        user_cfg: Settings | None = None,
    ) -> list[dict[str, Any]]:
        cfg = user_cfg or self.cfg
        st_map = self.status_for(user_id)
        out: list[dict[str, Any]] = []
        for p in PARSERS:
            sh = st_map[p.SOURCE]
            enabled = p.SOURCE in cfg.enabled_sources
            out.append(
                {
                    "source": p.SOURCE,
                    "name": p.NAME,
                    "enabled": enabled,
                    "state": sh.state if enabled else "",
                    "detail": sh.detail if enabled else "отключён",
                    "updated_at": sh.updated_at,
                }
            )
        return out

    async def _deliver_one(self, chat_id: int, vac: Vacancy) -> bool:
        if self.deliver_vacancy_to is not None:
            return await self.deliver_vacancy_to(chat_id, vac)
        if self.deliver_vacancy is not None:
            return await self.deliver_vacancy(vac)
        return False

    async def _send_overflow(self, chat_id: int, pending_total: int, batch_limit: int) -> None:
        if self.on_overflow_to is not None:
            await self.on_overflow_to(chat_id, pending_total, batch_limit)
        elif self.on_overflow is not None:
            await self.on_overflow(pending_total, batch_limit)

    async def _send_morning(self, chat_id: int, pending_total: int, batch_limit: int) -> None:
        if self.on_morning_digest_to is not None:
            await self.on_morning_digest_to(chat_id, pending_total, batch_limit)
        elif self.on_morning_digest is not None:
            await self.on_morning_digest(pending_total, batch_limit)

    @property
    def has_delivery(self) -> bool:
        return (self.deliver_vacancy_to is not None) or (self.deliver_vacancy is not None)

    async def cycle(self, *, force: bool = False, only_user_id: int | None = None) -> CycleReport:
        """Единый умный цикл парсинга по всем активным пользователям (или одному при ручной проверке)."""
        aggregate = CycleReport()

        async with self._cycle_lock:
            self.events.emit("cycle_started", {"force": force}, user_id=only_user_id)
            try:
                await self._maybe_prune()

                if only_user_id is not None:
                    one = await self.storage.get_user(only_user_id)
                    users = [one] if (one and one["status"] == "active") else []
                else:
                    users = await self.storage.list_active_users()

                # Фильтруем тех, кто на паузе (если это не ручная force-проверка)
                active_contexts: list[tuple[dict[str, Any], Settings]] = []
                for u in users:
                    uid = int(u["id"])
                    is_paused = bool(u["paused"]) or (uid == self.storage.admin_user_id and self.paused)
                    if is_paused and not force:
                        continue
                    u_cfg = self.storage.build_user_settings(u, self.cfg)
                    active_contexts.append((u, u_cfg))

                if not active_contexts:
                    return aggregate

                # 1. Дедуплицируем поисковые запросы всех пользователей по (source, cities, keywords, flags)
                # sig -> (parser, sample_cfg)
                fetch_plan: dict[tuple[Any, ...], tuple[BaseParser, Settings]] = {}
                per_source_count: dict[str, int] = {p.SOURCE: 0 for p in PARSERS}
                user_sigs: dict[int, dict[str, tuple[Any, ...]]] = {}

                now_hm = datetime.now().strftime("%H:%M:%S")
                for u, u_cfg in active_contexts:
                    uid = int(u["id"])
                    st_map = self.status_for(uid)
                    u_map: dict[str, tuple[Any, ...]] = {}
                    for p in PARSERS:
                        if p.SOURCE in u_cfg.enabled_sources:
                            sig = _fetch_signature(p.SOURCE, u_cfg)
                            if sig not in fetch_plan:
                                if per_source_count[p.SOURCE] < MAX_FETCH_GROUPS_PER_SOURCE:
                                    fetch_plan[sig] = (p, u_cfg)
                                    per_source_count[p.SOURCE] += 1
                            if sig in fetch_plan:
                                u_map[p.SOURCE] = sig
                        else:
                            st_map[p.SOURCE] = SourceHealth(
                                source=p.SOURCE, name=p.NAME, state="", detail="отключён", updated_at=now_hm
                            )
                    user_sigs[uid] = u_map

                # 2. Выполняем уникальные запросы (параллельно по разным сайтам, последовательно внутри хоста)
                by_source: dict[str, list[tuple[tuple[Any, ...], BaseParser, Settings]]] = {p.SOURCE: [] for p in PARSERS}
                for sig, (parser, sample_cfg) in fetch_plan.items():
                    by_source[parser.SOURCE].append((sig, parser, sample_cfg))

                async def _run_source_queue(
                    items: list[tuple[tuple[Any, ...], BaseParser, Settings]]
                ) -> list[tuple[tuple[Any, ...], list[Vacancy], Exception | None]]:
                    out: list[tuple[tuple[Any, ...], list[Vacancy], Exception | None]] = []
                    for sig, parser, sample_cfg in items:
                        _, vacs, exc = await self._fetch_one(parser, sample_cfg)
                        out.append((sig, vacs, exc))
                    return out

                grouped_results = await asyncio.gather(
                    *(_run_source_queue(queue) for queue in by_source.values() if queue),
                    return_exceptions=False,
                )
                fetch_cache: dict[tuple[Any, ...], tuple[list[Vacancy], Exception | None]] = {}
                for group in grouped_results:
                    for sig, vacs, exc in group:
                        fetch_cache[sig] = (vacs, exc)

                # 3. Обрабатываем результаты персонально для каждого пользователя
                parsers_by_src = {p.SOURCE: p for p in PARSERS}
                for u, u_cfg in active_contexts:
                    uid = int(u["id"])
                    u_report = await self._process_user(
                        u,
                        u_cfg,
                        user_sigs.get(uid, {}),
                        fetch_cache,
                        parsers_by_src,
                        force=force,
                    )
                    if only_user_id is not None or uid == self.storage.admin_user_id:
                        aggregate.found += u_report.found
                        aggregate.passing += u_report.passing
                        aggregate.fresh += u_report.fresh
                        aggregate.sent += u_report.sent
                        aggregate.queued += u_report.queued
                        aggregate.errors += u_report.errors
                        aggregate.quiet_mode = u_report.quiet_mode
                        aggregate.morning_wakeup = u_report.morning_wakeup
                        aggregate.fresh_vacancies.extend(u_report.fresh_vacancies)
                    self.events.emit("cycle_finished", u_report.to_dict(), user_id=uid)
            finally:
                if only_user_id is None:
                    self.events.emit("cycle_finished", aggregate.to_dict())

        return aggregate

    async def _process_user(
        self,
        user: dict[str, Any],
        u_cfg: Settings,
        sigs_map: dict[str, tuple[Any, ...]],
        fetch_cache: dict[tuple[Any, ...], tuple[list[Vacancy], Exception | None]],
        parsers_by_src: dict[str, BaseParser],
        *,
        force: bool = False,
    ) -> CycleReport:
        uid = int(user["id"])
        chat_id = int(u_cfg.chat_id or 0)
        report = CycleReport()
        blocked = await self.storage.get_blocked_company_norms(uid)

        can_deliver = self.has_delivery and chat_id != 0
        quiet_mode = can_deliver and (not force) and is_quiet_now(u_cfg)
        was_quiet = self._user_was_quiet.get(uid, False)
        morning_wakeup = can_deliver and (not quiet_mode) and was_quiet
        self._user_was_quiet[uid] = quiet_mode
        report.quiet_mode = quiet_mode
        report.morning_wakeup = morning_wakeup

        send_budget = u_cfg.max_send_per_cycle if (can_deliver and not quiet_mode) else 0

        for src, sig in sigs_map.items():
            parser = parsers_by_src[src]
            vacs, exc = fetch_cache.get(sig, ([], None))
            sub = await self._process_source(
                parser,
                vacs,
                exc,
                force=force,
                blocked_companies=blocked,
                send_budget=send_budget,
                has_delivery=can_deliver,
                user_id=uid,
                user_cfg=u_cfg,
                user_paused=bool(user["paused"]),
            )
            send_budget = max(0, send_budget - sub.sent)
            report.found += sub.found
            report.passing += sub.passing
            report.fresh += sub.fresh
            report.sent += sub.sent
            report.queued += sub.queued
            report.errors += sub.errors
            report.fresh_vacancies.extend(sub.fresh_vacancies)

        if quiet_mode and report.queued > 0:
            log.info(
                "[user=%d] Тихие часы (%s–%s): %d новых вакансий отложено в очередь",
                uid, u_cfg.quiet_start, u_cfg.quiet_end, report.queued,
            )
        elif can_deliver and (not user["paused"] or force):
            pending_total = await self.storage.count_pending(uid)
            if morning_wakeup and pending_total > 0:
                await self._send_morning(chat_id, pending_total, u_cfg.max_send_per_cycle)
            elif report.queued > 0 and pending_total > 0:
                await self._send_overflow(chat_id, pending_total, u_cfg.max_send_per_cycle)

        return report

    async def _fetch_one(
        self, parser: BaseParser, cfg: Settings | None = None
    ) -> tuple[BaseParser, list[Vacancy], Exception | None]:
        try:
            vacs = await parser.parse(self.fetcher, cfg or self.cfg)
            return parser, vacs, None
        except Exception as exc:
            return parser, [], exc

    async def _process_source(
        self,
        parser: BaseParser,
        vacs: list[Vacancy],
        exc: Exception | None,
        *,
        force: bool = False,
        blocked_companies: set[str] | None = None,
        send_budget: int | None = None,
        has_delivery: bool = True,
        user_id: int | None = None,
        user_cfg: Settings | None = None,
        user_paused: bool = False,
    ) -> CycleReport:
        uid = self.storage.admin_user_id if user_id is None else int(user_id)
        cfg = user_cfg or self.cfg
        st_map = self.status_for(uid)
        src = parser.SOURCE
        now_hm = datetime.now().strftime("%H:%M:%S")
        sub = CycleReport()

        if exc is not None:
            st_map[src] = SourceHealth(
                source=src, name=parser.NAME, state="error", detail=f"{type(exc).__name__}: {exc}", updated_at=now_hm
            )
            log.error("[%s] ошибка: %s", parser.NAME, exc)
            sub.errors = 1
            return sub

        try:
            passing = [v for v in vacs if allowed(v, cfg, blocked_companies=blocked_companies)]
            seeded, fresh = await self.storage.filter_new(passing, source=src, cfg=cfg, user_id=uid)

            sub.found = len(vacs)
            sub.passing = len(passing)
            sub.fresh = len(fresh)
            sub.fresh_vacancies = list(fresh)

            if seeded:
                st_map[src] = SourceHealth(
                    source=src,
                    name=parser.NAME,
                    state="ok",
                    detail=f"первый прогон: {len(passing)} запомнено без отправки",
                    updated_at=now_hm,
                )
                log.info("[u%d][%s] первый прогон: %d вакансий засвечено (без отправки)", uid, parser.NAME, len(passing))
                return sub

            if not has_delivery or not self.has_delivery:
                st_map[src] = SourceHealth(
                    source=src,
                    name=parser.NAME,
                    state="ok",
                    detail=f"найдено {len(vacs)}, фильтр: {len(passing)}, новых: {len(fresh)}",
                    updated_at=now_hm,
                )
                return sub

            budget = cfg.max_send_per_cycle if send_budget is None else max(0, send_budget)
            to_send = fresh[:budget]
            overflow = fresh[budget:]

            sent = 0
            send_aborted = False
            is_paused_now = user_paused or (uid == self.storage.admin_user_id and self.paused)
            for vac in to_send:
                if is_paused_now and not force:
                    send_aborted = True
                    break
                if cfg.chat_id == 0:
                    log.warning("[u%d] CHAT_ID не известен — вакансии повторятся позже", uid)
                    send_aborted = True
                    break
                if await self._deliver_one(cfg.chat_id, vac):
                    sent += 1
                    if cfg.tg_pause > 0:
                        await asyncio.sleep(cfg.tg_pause)
                else:
                    send_aborted = True
                    break

            if sent:
                await self.storage.mark_sent([v.dedup_id for v in to_send[:sent]], user_id=uid)
            if send_aborted and sent < len(to_send):
                await self.storage.forget([v.dedup_id for v in to_send[sent:]], user_id=uid)

            sub.sent = sent
            sub.queued = len(overflow)
            extra_q = f", в очереди: {len(overflow)}" if overflow else ""
            st_map[src] = SourceHealth(
                source=src,
                name=parser.NAME,
                state="ok",
                detail=f"найдено {len(vacs)}, фильтр: {len(passing)}, новых: {len(fresh)}, отпр.: {sent}{extra_q}",
                updated_at=now_hm,
            )
            u_tag = f"[u{uid}]" if uid != self.storage.admin_user_id else ""
            log.info(
                "%s[%s] собрано %d → фильтры %d → новых %d → отправлено %d (очередь: %d)",
                u_tag, parser.NAME, len(vacs), len(passing), len(fresh), sent, len(overflow),
            )
        except Exception as proc_exc:
            st_map[src] = SourceHealth(
                source=src, name=parser.NAME, state="error", detail=f"{type(proc_exc).__name__}: {proc_exc}", updated_at=now_hm
            )
            log.error("[u%d][%s] ошибка обработки: %s", uid, parser.NAME, proc_exc)
            sub.errors = 1

        return sub

    async def _maybe_prune(self) -> None:
        now = time.monotonic()
        if now - self._last_prune_ts < 86400:
            return
        self._last_prune_ts = now
        pruned = await self.storage.prune_old_seen(self.cfg.retention_days)
        if pruned > 0:
            log.info("Автоочистка БД: удалено %d старых записей (> %d дн.)", pruned, self.cfg.retention_days)

    async def poll_forever(self) -> None:
        """Фоновый бесконечный цикл опроса."""
        while True:
            try:
                await self.cycle()
            except Exception:
                log.exception("Цикл опроса упал — повторю на следующей итерации")
            interval = max(30.0, self.cfg.check_interval) * random.uniform(0.9, 1.1)
            log.debug("Следующая проверка через ~%.0f сек", interval)
            await asyncio.sleep(interval)
