"""Пакет локального Web-дашборда."""

from __future__ import annotations

from app.web.server import WebDashboard
from app.web.tunnel import CloudflareTunnel

__all__ = ["CloudflareTunnel", "WebDashboard"]
