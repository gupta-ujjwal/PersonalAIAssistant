"""Persistent storage for per-user digest configuration."""

import logging
import os
from datetime import datetime, timezone

import aiosqlite

logger = logging.getLogger(__name__)

DIGEST_SCHEMA = """
CREATE TABLE IF NOT EXISTS digest_config (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    frequency TEXT NOT NULL DEFAULT 'daily',
    hour INTEGER NOT NULL DEFAULT 9,
    minute INTEGER NOT NULL DEFAULT 0,
    last_sent_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_digest_user ON digest_config(user_id);
"""


class DigestDB:
    """SQLite-backed storage for digest scheduling preferences."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def init(self) -> None:
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(DIGEST_SCHEMA)
        await self._db.commit()
        logger.info("Digest database initialized at %s", self._db_path)

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    async def get_config(self, user_id: int) -> dict | None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT user_id, enabled, frequency, hour, minute, last_sent_at, updated_at "
            "FROM digest_config WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def set_config(
        self,
        user_id: int,
        enabled: bool | None = None,
        frequency: str | None = None,
        hour: int | None = None,
        minute: int | None = None,
    ) -> dict:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        existing = await self.get_config(user_id)
        if existing is None:
            _enabled = enabled if enabled is not None else True
            _frequency = frequency or "daily"
            _hour = hour if hour is not None else 9
            _minute = minute if minute is not None else 0
            await self._db.execute(
                "INSERT INTO digest_config (user_id, enabled, frequency, hour, minute, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, int(_enabled), _frequency, _hour, _minute, now),
            )
        else:
            _enabled = enabled if enabled is not None else bool(existing["enabled"])
            _frequency = frequency or existing["frequency"]
            _hour = hour if hour is not None else existing["hour"]
            _minute = minute if minute is not None else existing["minute"]
            await self._db.execute(
                "UPDATE digest_config SET enabled = ?, frequency = ?, hour = ?, minute = ?, updated_at = ? "
                "WHERE user_id = ?",
                (int(_enabled), _frequency, _hour, _minute, now, user_id),
            )
        await self._db.commit()
        return {
            "user_id": user_id,
            "enabled": _enabled,
            "frequency": _frequency,
            "hour": _hour,
            "minute": _minute,
            "updated_at": now,
        }

    async def mark_sent(self, user_id: int) -> None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        await self._db.execute(
            "UPDATE digest_config SET last_sent_at = ? WHERE user_id = ?",
            (now, user_id),
        )
        await self._db.commit()

    async def get_all_enabled(self) -> list[dict]:
        """Return all enabled digest configs."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT user_id, enabled, frequency, hour, minute, last_sent_at, updated_at "
            "FROM digest_config WHERE enabled = 1"
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]
