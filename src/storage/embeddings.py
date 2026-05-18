import json
import logging
import math
import os
from datetime import datetime, timezone

import aiosqlite

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    note_id INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    embedding TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_embeddings_note ON embeddings(user_id, note_id);
CREATE INDEX IF NOT EXISTS idx_embeddings_user ON embeddings(user_id);
"""


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


class EmbeddingsDB:
    """SQLite-backed vector store for note embeddings."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def init(self) -> None:
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        logger.info("Embeddings database initialized at %s", self._db_path)

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    async def store_embedding(
        self, user_id: int, note_id: int, content_hash: str, embedding: list[float]
    ) -> None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        now = datetime.now(timezone.utc).isoformat()
        embedding_json = json.dumps(embedding)
        await self._db.execute(
            "INSERT INTO embeddings (user_id, note_id, content_hash, embedding, created_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, note_id) DO UPDATE SET "
            "content_hash = excluded.content_hash, embedding = excluded.embedding, created_at = excluded.created_at",
            (user_id, note_id, content_hash, embedding_json, now),
        )
        await self._db.commit()

    async def delete_embedding(self, user_id: int, note_id: int) -> None:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        await self._db.execute(
            "DELETE FROM embeddings WHERE user_id = ? AND note_id = ?",
            (user_id, note_id),
        )
        await self._db.commit()

    async def search(
        self, user_id: int, query_embedding: list[float], limit: int = 10
    ) -> list[dict]:
        """Find the most similar note IDs by cosine similarity.

        Returns list of {"note_id": int, "score": float} sorted by score descending.
        """
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT note_id, embedding FROM embeddings WHERE user_id = ?",
            (user_id,),
        )
        rows = await cursor.fetchall()

        scored = []
        for row in rows:
            try:
                emb = json.loads(row["embedding"])
            except (json.JSONDecodeError, TypeError):
                continue
            score = cosine_similarity(query_embedding, emb)
            scored.append({"note_id": row["note_id"], "score": score})

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    async def has_embedding(self, user_id: int, note_id: int, content_hash: str) -> bool:
        """Check if a note already has an up-to-date embedding."""
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT 1 FROM embeddings WHERE user_id = ? AND note_id = ? AND content_hash = ?",
            (user_id, note_id, content_hash),
        )
        return await cursor.fetchone() is not None

    async def count(self, user_id: int) -> int:
        if self._db is None:
            raise RuntimeError("Database not initialized")
        cursor = await self._db.execute(
            "SELECT COUNT(*) as cnt FROM embeddings WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
        return row["cnt"] if row else 0
