import logging
import os
from datetime import datetime, timedelta, timezone

import aiosqlite

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'medium',
    status TEXT NOT NULL DEFAULT 'todo',
    due_date TEXT,
    tags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_user_id ON tasks(user_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(user_id, status);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(user_id, due_date);
"""


class TasksDB:
    """SQLite-backed persistent storage for user tasks/todos."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def init(self) -> None:
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        logger.info("Tasks database initialized at %s", self._db_path)

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    async def create_task(
        self,
        user_id: int,
        title: str,
        description: str = "",
        priority: str = "medium",
        due_date: str | None = None,
        tags: str = "",
    ) -> dict:
        """Create a new task. Returns the created task."""
        now = self._now()
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "INSERT INTO tasks (user_id, title, description, priority, status, due_date, tags, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'todo', ?, ?, ?, ?)",
            (user_id, title, description, priority, due_date, tags, now, now),
        )
        await self._db.commit()
        return {
            "id": cursor.lastrowid,
            "title": title,
            "description": description,
            "priority": priority,
            "status": "todo",
            "due_date": due_date,
            "tags": tags,
            "created_at": now,
        }

    async def list_tasks(
        self,
        user_id: int,
        status: str | None = None,
        priority: str | None = None,
        tag: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """List tasks for a user with optional filters."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        conditions = ["user_id = ?"]
        params: list = [user_id]

        if status:
            conditions.append("status = ?")
            params.append(status)
        if priority:
            conditions.append("priority = ?")
            params.append(priority)
        if tag:
            escaped_tag = tag.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append("tags LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped_tag}%")

        params.append(limit)
        where = " AND ".join(conditions)
        cursor = await self._db.execute(
            f"SELECT id, title, description, priority, status, due_date, tags, created_at "
            f"FROM tasks WHERE {where} ORDER BY "
            f"CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, "
            f"due_date ASC NULLS LAST, created_at DESC LIMIT ?",
            params,
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def search_tasks(
        self, user_id: int, query: str, status: str | None = None, limit: int = 20
    ) -> list[dict]:
        """Search tasks by keyword in title or description."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        conditions = ["user_id = ?", "(title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')"]
        params: list = [user_id, pattern, pattern]
        if status:
            conditions.append("status = ?")
            params.append(status)
        params.append(limit)
        where = " AND ".join(conditions)
        cursor = await self._db.execute(
            f"SELECT id, title, description, priority, status, due_date, tags, created_at "
            f"FROM tasks WHERE {where} ORDER BY created_at DESC LIMIT ?",
            params,
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_task(self, user_id: int, task_id: int) -> dict | None:
        """Get a single task by ID (scoped to user)."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, title, description, priority, status, due_date, tags, created_at "
            "FROM tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def update_task(
        self,
        user_id: int,
        task_id: int,
        title: str | None = None,
        description: str | None = None,
        priority: str | None = None,
        status: str | None = None,
        due_date: str | None = None,
        tags: str | None = None,
    ) -> dict | None:
        """Update fields on a task. Returns updated task or None if not found."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        updates = []
        params: list = []
        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if description is not None:
            updates.append("description = ?")
            params.append(description)
        if priority is not None:
            updates.append("priority = ?")
            params.append(priority)
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if due_date is not None:
            updates.append("due_date = ?")
            params.append(due_date if due_date != "" else None)
        if tags is not None:
            updates.append("tags = ?")
            params.append(tags)

        if not updates:
            return await self.get_task(user_id, task_id)

        updates.append("updated_at = ?")
        params.append(self._now())
        params.extend([task_id, user_id])

        await self._db.execute(
            f"UPDATE tasks SET {', '.join(updates)} WHERE id = ? AND user_id = ?",
            params,
        )
        await self._db.commit()
        return await self.get_task(user_id, task_id)

    async def complete_task(self, user_id: int, task_id: int) -> dict | None:
        """Mark a task as done."""
        return await self.update_task(user_id, task_id, status="done")

    async def delete_task(self, user_id: int, task_id: int) -> bool:
        """Delete a task by ID (scoped to user). Returns True if deleted."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "DELETE FROM tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        )
        await self._db.commit()
        return cursor.rowcount > 0

    async def get_stale_shopping_items(self, user_id: int, days: int = 3) -> list[dict]:
        """Get shopping items older than `days` that are still open."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cursor = await self._db.execute(
            "SELECT id, title, description, priority, status, due_date, tags, created_at "
            "FROM tasks WHERE user_id = ? AND status = 'todo' "
            "AND LOWER(tags) LIKE '%shopping%' AND created_at <= ? "
            "ORDER BY created_at ASC LIMIT 10",
            (user_id, cutoff),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_all_user_ids_with_shopping(self) -> list[int]:
        """Return distinct user IDs that have open shopping items."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT DISTINCT user_id FROM tasks "
            "WHERE status = 'todo' AND LOWER(tags) LIKE '%shopping%'"
        )
        rows = await cursor.fetchall()
        return [row["user_id"] for row in rows]

    async def get_due_today(self, user_id: int) -> list[dict]:
        """Get tasks due today (or overdue)."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cursor = await self._db.execute(
            "SELECT id, title, description, priority, status, due_date, tags, created_at "
            "FROM tasks WHERE user_id = ? AND status != 'done' AND due_date IS NOT NULL AND due_date <= ? "
            "ORDER BY due_date ASC, priority ASC",
            (user_id, today + "T23:59:59"),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]
