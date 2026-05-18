import logging
import os
from datetime import datetime, timezone

import aiosqlite

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notes_user_id ON notes(user_id);
"""


class NotesDB:
    """SQLite-backed persistent storage for user notes and ideas."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def init(self) -> None:
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        logger.info("Notes database initialized at %s", self._db_path)

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    async def save_note(
        self, user_id: int, content: str, title: str = "", tags: str = ""
    ) -> dict:
        """Save a new note. Returns the created note."""
        now = self._now()
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "INSERT INTO notes (user_id, title, content, tags, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, title, content, tags, now, now),
        )
        await self._db.commit()
        return {
            "id": cursor.lastrowid,
            "title": title,
            "content": content,
            "tags": tags,
            "created_at": now,
        }

    async def list_notes(self, user_id: int, limit: int = 20) -> list[dict]:
        """List recent notes for a user."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, title, content, tags, created_at FROM notes "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def search_notes(self, user_id: int, query: str, limit: int = 10) -> list[dict]:
        """Search notes by keyword in title, content, or tags."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        cursor = await self._db.execute(
            "SELECT id, title, content, tags, created_at FROM notes "
            "WHERE user_id = ? AND (title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\') "
            "ORDER BY created_at DESC LIMIT ?",
            (user_id, pattern, pattern, pattern, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_note(self, user_id: int, note_id: int) -> dict | None:
        """Get a single note by ID (scoped to user)."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, title, content, tags, created_at FROM notes "
            "WHERE id = ? AND user_id = ?",
            (note_id, user_id),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def delete_note(self, user_id: int, note_id: int) -> bool:
        """Delete a note by ID (scoped to user). Returns True if deleted."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "DELETE FROM notes WHERE id = ? AND user_id = ?",
            (note_id, user_id),
        )
        await self._db.commit()
        return cursor.rowcount > 0
