"""Пакет хранения данных."""

from __future__ import annotations

from app.storage.db import DatabaseManager
from app.storage.repository import Storage

__all__ = ["DatabaseManager", "Storage"]
