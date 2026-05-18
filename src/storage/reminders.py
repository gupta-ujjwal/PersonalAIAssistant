import logging
import os
from datetime import datetime, timezone

import aiosqlite

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    message TEXT NOT NULL,
    trigger_at TEXT NOT NULL,
    recurrence TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    fired_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_reminders_user_id ON reminders(user_id);
CREATE INDEX IF NOT EXISTS idx_reminders_active_trigger ON reminders(active, trigger_at);
"""


class RemindersDB:
    """SQLite-backed persistent storage for user reminders."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def init(self) -> None:
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        logger.info("Reminders database initialized at %s", self._db_path)

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    async def create_reminder(
        self, user_id: int, message: str, trigger_at: str, recurrence: str = ""
    ) -> dict:
        """Create a new reminder. trigger_at is an ISO 8601 UTC datetime string.
        recurrence is one of: '', 'daily', 'weekly', 'monthly', or a custom
        interval like 'every 2 days', 'every 3 hours'."""
        now = self._now()
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "INSERT INTO reminders (user_id, message, trigger_at, recurrence, active, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?)",
            (user_id, message, trigger_at, recurrence, now),
        )
        await self._db.commit()
        return {
            "id": cursor.lastrowid,
            "message": message,
            "trigger_at": trigger_at,
            "recurrence": recurrence,
            "created_at": now,
        }

    async def list_reminders(self, user_id: int, limit: int = 20) -> list[dict]:
        """List active reminders for a user, ordered by trigger time."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, message, trigger_at, recurrence, created_at FROM reminders "
            "WHERE user_id = ? AND active = 1 ORDER BY trigger_at ASC LIMIT ?",
            (user_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def cancel_reminder(self, user_id: int, reminder_id: int) -> bool:
        """Cancel (deactivate) a reminder. Returns True if found and cancelled."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "UPDATE reminders SET active = 0 WHERE id = ? AND user_id = ? AND active = 1",
            (reminder_id, user_id),
        )
        await self._db.commit()
        return cursor.rowcount > 0

    async def get_due_reminders(self) -> list[dict]:
        """Fetch all active reminders whose trigger_at is in the past (due now)."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        cursor = await self._db.execute(
            "SELECT id, user_id, message, trigger_at, recurrence, created_at FROM reminders "
            "WHERE active = 1 AND trigger_at <= ? ORDER BY trigger_at ASC",
            (now,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def mark_fired(self, reminder_id: int) -> None:
        """Mark a non-recurring reminder as fired (deactivate it)."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        await self._db.execute(
            "UPDATE reminders SET active = 0, fired_at = ? WHERE id = ?",
            (now, reminder_id),
        )
        await self._db.commit()

    async def reschedule(self, reminder_id: int, next_trigger_at: str) -> None:
        """Update the trigger_at for a recurring reminder's next occurrence."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        await self._db.execute(
            "UPDATE reminders SET trigger_at = ? WHERE id = ?",
            (next_trigger_at, reminder_id),
        )
        await self._db.commit()

    async def update_reminder(
        self,
        user_id: int,
        reminder_id: int,
        message: str | None = None,
        trigger_at: str | None = None,
        recurrence: str | None = None,
    ) -> dict | None:
        """Update fields on a reminder. Returns updated reminder or None if not found."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        updates = []
        params: list = []
        if message is not None:
            updates.append("message = ?")
            params.append(message)
        if trigger_at is not None:
            updates.append("trigger_at = ?")
            params.append(trigger_at)
        if recurrence is not None:
            updates.append("recurrence = ?")
            params.append(recurrence)

        if not updates:
            cursor = await self._db.execute(
                "SELECT id, message, trigger_at, recurrence, created_at FROM reminders "
                "WHERE id = ? AND user_id = ? AND active = 1",
                (reminder_id, user_id),
            )
            row = await cursor.fetchone()
            return dict(row) if row else None

        params.extend([reminder_id, user_id])
        await self._db.execute(
            f"UPDATE reminders SET {', '.join(updates)} WHERE id = ? AND user_id = ? AND active = 1",
            params,
        )
        await self._db.commit()
        cursor = await self._db.execute(
            "SELECT id, message, trigger_at, recurrence, created_at FROM reminders "
            "WHERE id = ? AND user_id = ? AND active = 1",
            (reminder_id, user_id),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
