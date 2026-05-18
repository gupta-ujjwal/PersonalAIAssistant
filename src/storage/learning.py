"""Persistent storage for user preferences, feedback, conversation summaries, and persona config."""

import json
import logging
import os
import re
import unicodedata
from datetime import datetime, timezone

import aiosqlite

logger = logging.getLogger(__name__)

LEARNING_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, key)
);

CREATE INDEX IF NOT EXISTS idx_prefs_user ON user_preferences(user_id);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    message_text TEXT NOT NULL DEFAULT '',
    assistant_response TEXT NOT NULL DEFAULT '',
    rating INTEGER NOT NULL DEFAULT 0,
    comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_user ON feedback(user_id);

CREATE TABLE IF NOT EXISTS conversation_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    summary TEXT NOT NULL,
    topics TEXT NOT NULL DEFAULT '',
    message_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_summaries_user ON conversation_summaries(user_id);

CREATE TABLE IF NOT EXISTS persona_config (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    persona_prompt TEXT NOT NULL DEFAULT '',
    traits TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_persona_user ON persona_config(user_id);

CREATE TABLE IF NOT EXISTS memory_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    fact TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    source_summary_id INTEGER,
    relevance_score REAL NOT NULL DEFAULT 1.0,
    access_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_facts_user ON memory_facts(user_id);
CREATE INDEX IF NOT EXISTS idx_facts_category ON memory_facts(user_id, category);
CREATE INDEX IF NOT EXISTS idx_facts_relevance ON memory_facts(user_id, relevance_score DESC);
"""


class LearningDB:
    """SQLite-backed storage for the continuous learning system."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def init(self) -> None:
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(LEARNING_SCHEMA)
        await self._db.commit()
        logger.info("Learning database initialized at %s", self._db_path)
        # One-time dedup cleanup for existing data
        await self._dedup_all_users()

    async def _dedup_all_users(self) -> None:
        """Run dedup cleanup across all users that have facts."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT DISTINCT user_id FROM memory_facts"
        )
        rows = await cursor.fetchall()
        for row in rows:
            removed = await self.dedup_existing_facts(row["user_id"])
            if removed > 0:
                logger.info("Startup dedup: cleaned %d duplicates for user %d", removed, row["user_id"])

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    # ── Preferences ──────────────────────────────────────────────

    async def set_preference(self, user_id: int, key: str, value: str) -> None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        await self._db.execute(
            "INSERT INTO user_preferences (user_id, key, value, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (user_id, key, value, now),
        )
        await self._db.commit()

    async def get_preference(self, user_id: int, key: str) -> str | None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT value FROM user_preferences WHERE user_id = ? AND key = ?",
            (user_id, key),
        )
        row = await cursor.fetchone()
        return row["value"] if row else None

    async def get_all_preferences(self, user_id: int) -> dict[str, str]:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT key, value FROM user_preferences WHERE user_id = ?",
            (user_id,),
        )
        rows = await cursor.fetchall()
        return {row["key"]: row["value"] for row in rows}

    # ── Feedback ─────────────────────────────────────────────────

    async def save_feedback(
        self,
        user_id: int,
        rating: int,
        comment: str = "",
        message_text: str = "",
        assistant_response: str = "",
    ) -> dict:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        cursor = await self._db.execute(
            "INSERT INTO feedback (user_id, message_text, assistant_response, rating, comment, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, message_text, assistant_response, rating, comment, now),
        )
        await self._db.commit()
        return {"id": cursor.lastrowid, "rating": rating, "comment": comment}

    async def get_recent_feedback(self, user_id: int, limit: int = 20) -> list[dict]:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, rating, comment, message_text, assistant_response, created_at "
            "FROM feedback WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_feedback_stats(self, user_id: int) -> dict:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT COUNT(*) as total, AVG(rating) as avg_rating, "
            "SUM(CASE WHEN rating >= 4 THEN 1 ELSE 0 END) as positive, "
            "SUM(CASE WHEN rating <= 2 THEN 1 ELSE 0 END) as negative "
            "FROM feedback WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else {"total": 0, "avg_rating": 0, "positive": 0, "negative": 0}

    # ── Conversation Summaries ───────────────────────────────────

    async def save_summary(
        self, user_id: int, summary: str, topics: str = "", message_count: int = 0
    ) -> dict:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        cursor = await self._db.execute(
            "INSERT INTO conversation_summaries (user_id, summary, topics, message_count, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, summary, topics, message_count, now),
        )
        await self._db.commit()
        return {"id": cursor.lastrowid, "summary": summary, "created_at": now}

    async def get_recent_summaries(self, user_id: int, limit: int = 5) -> list[dict]:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, summary, topics, message_count, created_at "
            "FROM conversation_summaries WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def search_summaries(self, user_id: int, query: str, limit: int = 5) -> list[dict]:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        cursor = await self._db.execute(
            "SELECT id, summary, topics, message_count, created_at "
            "FROM conversation_summaries WHERE user_id = ? AND (summary LIKE ? ESCAPE '\\' OR topics LIKE ? ESCAPE '\\') "
            "ORDER BY created_at DESC LIMIT ?",
            (user_id, pattern, pattern, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    # ── Persona Config ───────────────────────────────────────────

    async def get_persona(self, user_id: int) -> dict | None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT persona_prompt, traits, updated_at FROM persona_config WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        try:
            traits = json.loads(row["traits"]) if row["traits"] else {}
        except (json.JSONDecodeError, TypeError):
            traits = {}
        return {
            "persona_prompt": row["persona_prompt"],
            "traits": traits,
            "updated_at": row["updated_at"],
        }

    async def save_persona(self, user_id: int, persona_prompt: str, traits: dict) -> None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        traits_json = json.dumps(traits)
        await self._db.execute(
            "INSERT INTO persona_config (user_id, persona_prompt, traits, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET persona_prompt = excluded.persona_prompt, "
            "traits = excluded.traits, updated_at = excluded.updated_at",
            (user_id, persona_prompt, traits_json, now),
        )
        await self._db.commit()

    # ── Memory Facts ──────────────────────────────────────────────

    @staticmethod
    def _normalize_fact(text: str) -> str:
        """Normalize a fact string for dedup comparison.

        Lowercases, strips punctuation/extra whitespace, and normalizes unicode
        so that "I work at Google", "i work at google." and "I  work at  Google!"
        all compare equal.
        """
        text = unicodedata.normalize("NFKC", text).lower()
        text = re.sub(r"[^\w\s]", "", text)  # drop punctuation
        text = re.sub(r"\s+", " ", text).strip()
        return text

    async def _find_duplicate_fact(
        self, user_id: int, normalized: str
    ) -> dict | None:
        """Return the existing fact row if a duplicate exists for this user."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, fact, category, relevance_score, access_count "
            "FROM memory_facts WHERE user_id = ?",
            (user_id,),
        )
        rows = await cursor.fetchall()
        for row in rows:
            if self._normalize_fact(row["fact"]) == normalized:
                return dict(row)
        return None

    async def save_facts(
        self, user_id: int, facts: list[dict], source_summary_id: int | None = None
    ) -> int:
        """Save extracted facts with dedup. Each dict has 'fact' and optional 'category'.

        If a fact already exists (normalized text match), boosts its relevance
        instead of inserting a duplicate. Returns the number of *new* facts saved.
        """
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        new_count = 0
        for f in facts:
            fact_text = f.get("fact", "").strip()
            if not fact_text:
                continue
            category = f.get("category", "general")
            normalized = self._normalize_fact(fact_text)
            if not normalized:
                continue

            existing = await self._find_duplicate_fact(user_id, normalized)
            if existing:
                # Boost relevance of existing fact (cap at 2.0)
                new_score = min(existing["relevance_score"] + 0.1, 2.0)
                await self._db.execute(
                    "UPDATE memory_facts SET relevance_score = ?, last_accessed_at = ? "
                    "WHERE id = ?",
                    (new_score, now, existing["id"]),
                )
                logger.debug(
                    "Dedup: boosted existing fact id=%d for user %d (score %.2f)",
                    existing["id"], user_id, new_score,
                )
            else:
                await self._db.execute(
                    "INSERT INTO memory_facts (user_id, fact, category, source_summary_id, "
                    "relevance_score, access_count, created_at, last_accessed_at) "
                    "VALUES (?, ?, ?, ?, 1.0, 0, ?, ?)",
                    (user_id, fact_text, category, source_summary_id, now, now),
                )
                new_count += 1
        await self._db.commit()
        return new_count

    async def dedup_existing_facts(self, user_id: int) -> int:
        """One-time cleanup: remove duplicate facts for a user.

        Keeps the fact with the highest relevance_score (ties broken by newest).
        Returns the number of duplicates removed.
        """
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, fact, relevance_score, created_at FROM memory_facts "
            "WHERE user_id = ? ORDER BY relevance_score DESC, created_at DESC",
            (user_id,),
        )
        rows = await cursor.fetchall()

        seen: dict[str, int] = {}  # normalized -> best row id
        to_delete: list[int] = []
        for row in rows:
            norm = self._normalize_fact(row["fact"])
            if norm in seen:
                to_delete.append(row["id"])
            else:
                seen[norm] = row["id"]

        if to_delete:
            placeholders = ",".join("?" for _ in to_delete)
            await self._db.execute(
                f"DELETE FROM memory_facts WHERE id IN ({placeholders})",
                to_delete,
            )
            await self._db.commit()
            logger.info(
                "Dedup cleanup: removed %d duplicate facts for user %d",
                len(to_delete), user_id,
            )
        return len(to_delete)

    async def get_relevant_facts(
        self, user_id: int, limit: int = 15
    ) -> list[dict]:
        """Get the most relevant facts for a user, ordered by relevance score and recency."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT id, fact, category, relevance_score, access_count, created_at, last_accessed_at "
            "FROM memory_facts WHERE user_id = ? "
            "ORDER BY relevance_score DESC, last_accessed_at DESC LIMIT ?",
            (user_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def search_facts(
        self, user_id: int, query: str, limit: int = 10
    ) -> list[dict]:
        """Search facts by keyword."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        cursor = await self._db.execute(
            "SELECT id, fact, category, relevance_score, created_at "
            "FROM memory_facts WHERE user_id = ? AND (fact LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\') "
            "ORDER BY relevance_score DESC, created_at DESC LIMIT ?",
            (user_id, pattern, pattern, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def touch_facts(self, user_id: int, fact_ids: list[int]) -> None:
        """Mark facts as recently accessed (boosts relevance)."""
        if not fact_ids:
            return
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = self._now()
        placeholders = ",".join("?" for _ in fact_ids)
        await self._db.execute(
            f"UPDATE memory_facts SET access_count = access_count + 1, "
            f"last_accessed_at = ? WHERE user_id = ? AND id IN ({placeholders})",
            [now, user_id] + fact_ids,
        )
        await self._db.commit()

    async def decay_facts(self, user_id: int, decay_factor: float = 0.95) -> None:
        """Apply decay to all facts' relevance scores. Call periodically."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        await self._db.execute(
            "UPDATE memory_facts SET relevance_score = MAX(relevance_score * ?, 0.1) "
            "WHERE user_id = ?",
            (decay_factor, user_id),
        )
        # Remove very old, low-relevance facts (keep DB clean)
        await self._db.execute(
            "DELETE FROM memory_facts WHERE user_id = ? AND relevance_score <= 0.1 AND access_count = 0",
            (user_id,),
        )
        await self._db.commit()
