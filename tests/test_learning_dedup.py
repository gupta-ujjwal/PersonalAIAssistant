"""Tests for memory_facts deduplication in LearningDB."""

import os
import tempfile

import pytest
import pytest_asyncio

from src.storage.learning import LearningDB


@pytest_asyncio.fixture
async def db():
    """Create a temporary LearningDB for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_learning.db")
        learning_db = LearningDB(db_path)
        await learning_db.init()
        yield learning_db
        await learning_db.close()


USER_ID = 12345


class TestNormalizeFact:
    def test_lowercases(self):
        assert LearningDB._normalize_fact("I Work At Google") == "i work at google"

    def test_strips_punctuation(self):
        assert LearningDB._normalize_fact("I work at Google.") == "i work at google"
        assert LearningDB._normalize_fact("I work at Google!") == "i work at google"

    def test_collapses_whitespace(self):
        assert LearningDB._normalize_fact("I  work  at  Google") == "i work at google"

    def test_strips_leading_trailing(self):
        assert LearningDB._normalize_fact("  I work at Google  ") == "i work at google"

    def test_unicode_normalization(self):
        # Full-width characters -> ASCII
        assert LearningDB._normalize_fact("\uff29 work") == "i work"


class TestSaveFactsDedup:
    @pytest.mark.asyncio
    async def test_exact_duplicate_not_inserted(self, db):
        facts = [{"fact": "I work at Google", "category": "personal"}]
        count1 = await db.save_facts(USER_ID, facts)
        count2 = await db.save_facts(USER_ID, facts)

        assert count1 == 1
        assert count2 == 0  # duplicate, not inserted

        all_facts = await db.get_relevant_facts(USER_ID, limit=100)
        assert len(all_facts) == 1

    @pytest.mark.asyncio
    async def test_near_duplicate_not_inserted(self, db):
        await db.save_facts(USER_ID, [{"fact": "I work at Google"}])
        # Same meaning, different punctuation/casing
        count = await db.save_facts(USER_ID, [{"fact": "i work at google."}])

        assert count == 0
        all_facts = await db.get_relevant_facts(USER_ID, limit=100)
        assert len(all_facts) == 1

    @pytest.mark.asyncio
    async def test_duplicate_boosts_relevance(self, db):
        await db.save_facts(USER_ID, [{"fact": "I work at Google"}])
        facts_before = await db.get_relevant_facts(USER_ID, limit=1)
        score_before = facts_before[0]["relevance_score"]

        await db.save_facts(USER_ID, [{"fact": "I work at Google"}])
        facts_after = await db.get_relevant_facts(USER_ID, limit=1)
        score_after = facts_after[0]["relevance_score"]

        assert score_after > score_before

    @pytest.mark.asyncio
    async def test_relevance_capped_at_2(self, db):
        await db.save_facts(USER_ID, [{"fact": "I work at Google"}])
        # Boost many times
        for _ in range(20):
            await db.save_facts(USER_ID, [{"fact": "I work at Google"}])

        facts = await db.get_relevant_facts(USER_ID, limit=1)
        assert facts[0]["relevance_score"] <= 2.0

    @pytest.mark.asyncio
    async def test_different_facts_both_saved(self, db):
        facts = [
            {"fact": "I work at Google", "category": "personal"},
            {"fact": "I like Python", "category": "preference"},
        ]
        count = await db.save_facts(USER_ID, facts)
        assert count == 2

        all_facts = await db.get_relevant_facts(USER_ID, limit=100)
        assert len(all_facts) == 2

    @pytest.mark.asyncio
    async def test_different_users_can_have_same_fact(self, db):
        facts = [{"fact": "I work at Google"}]
        count1 = await db.save_facts(USER_ID, facts)
        count2 = await db.save_facts(USER_ID + 1, facts)

        assert count1 == 1
        assert count2 == 1

    @pytest.mark.asyncio
    async def test_empty_fact_skipped(self, db):
        facts = [{"fact": ""}, {"fact": "   "}, {"fact": "valid fact"}]
        count = await db.save_facts(USER_ID, facts)
        assert count == 1


class TestDedupExistingFacts:
    @pytest.mark.asyncio
    async def test_removes_duplicates(self, db):
        # Manually insert duplicates (bypassing dedup in save_facts)
        assert db._db is not None
        now = db._now()
        for _ in range(3):
            await db._db.execute(
                "INSERT INTO memory_facts (user_id, fact, category, relevance_score, "
                "access_count, created_at, last_accessed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (USER_ID, "I work at Google", "personal", 1.0, 0, now, now),
            )
        await db._db.commit()

        all_before = await db.get_relevant_facts(USER_ID, limit=100)
        assert len(all_before) == 3

        removed = await db.dedup_existing_facts(USER_ID)
        assert removed == 2

        all_after = await db.get_relevant_facts(USER_ID, limit=100)
        assert len(all_after) == 1

    @pytest.mark.asyncio
    async def test_keeps_highest_relevance(self, db):
        assert db._db is not None
        now = db._now()
        # Insert same fact with different relevance scores
        await db._db.execute(
            "INSERT INTO memory_facts (user_id, fact, category, relevance_score, "
            "access_count, created_at, last_accessed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (USER_ID, "I work at Google", "personal", 0.5, 0, now, now),
        )
        await db._db.execute(
            "INSERT INTO memory_facts (user_id, fact, category, relevance_score, "
            "access_count, created_at, last_accessed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (USER_ID, "i work at google.", "personal", 1.5, 3, now, now),
        )
        await db._db.commit()

        await db.dedup_existing_facts(USER_ID)
        remaining = await db.get_relevant_facts(USER_ID, limit=100)
        assert len(remaining) == 1
        assert remaining[0]["relevance_score"] == 1.5

    @pytest.mark.asyncio
    async def test_no_duplicates_no_change(self, db):
        await db.save_facts(USER_ID, [
            {"fact": "I work at Google"},
            {"fact": "I like Python"},
        ])
        removed = await db.dedup_existing_facts(USER_ID)
        assert removed == 0
