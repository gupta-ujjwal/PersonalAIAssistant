"""Tests for the Alexa skill endpoint (src/webapp/alexa.py)."""

import asyncio
from datetime import datetime, timedelta, timezone

from src.config import parse_alexa_user_map
from src.webapp import alexa

ALEXA_USER = "amzn1.ask.account.AAA"
TELEGRAM_ID = 11111111
USER_MAP = {ALEXA_USER: TELEGRAM_ID}


# ── Fakes ──────────────────────────────────────────────────────────


class FakeAI:
    """Stand-in for AIClient — records calls, optionally sleeps before replying."""

    def __init__(self, reply: str = "ok", delay: float = 0.0, raises: bool = False):
        self.reply = reply
        self.delay = delay
        self.raises = raises
        self.calls: list[tuple[int, str]] = []

    async def chat(self, user_id: int, message: str) -> str:
        self.calls.append((user_id, message))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises:
            raise RuntimeError("agent boom")
        return self.reply


class FakeBot:
    """Stand-in for the aiogram Bot — records send_message calls."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))


async def _drain_background_tasks() -> None:
    """Wait for every in-flight background task (agent run + Telegram push)."""
    for _ in range(100):
        tasks = list(alexa._background_tasks)
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)  # let done-callbacks schedule follow-up tasks


def _intent_payload(query, alexa_user_id=ALEXA_USER, intent_name="AskZarvisIntent"):
    intent: dict = {"name": intent_name}
    if query is not None:
        intent["slots"] = {"query": {"name": "query", "value": query}}
    else:
        intent["slots"] = {}
    return {
        "request": {"type": "IntentRequest", "intent": intent},
        "context": {"System": {"user": {"userId": alexa_user_id}}},
    }


def _speech(response: dict) -> str:
    return response["response"]["outputSpeech"]["text"]


# ── strip_markdown ─────────────────────────────────────────────────


class TestStripMarkdown:
    def test_empty(self):
        assert alexa.strip_markdown("") == ""

    def test_plain_text_unchanged(self):
        assert alexa.strip_markdown("just plain text") == "just plain text"

    def test_strips_bold_and_italic(self):
        assert alexa.strip_markdown("**bold** and *italic*") == "bold and italic"
        assert alexa.strip_markdown("__b__ and _i_") == "b and i"

    def test_strips_inline_code(self):
        assert alexa.strip_markdown("run `pytest` now") == "run pytest now"

    def test_strips_headings_and_bullets(self):
        out = alexa.strip_markdown("# Title\n- one\n- two\n1. three")
        assert "#" not in out
        assert out == "Title\none\ntwo\nthree"

    def test_strips_links_to_label(self):
        assert alexa.strip_markdown("see [the docs](http://x.com)") == "see the docs"

    def test_strips_code_fence_keeps_inner(self):
        out = alexa.strip_markdown("here:\n```python\nx = 1\n```")
        assert "```" not in out
        assert "x = 1" in out


# ── parse_alexa_user_map ───────────────────────────────────────────


class TestParseUserMap:
    def test_empty(self):
        assert parse_alexa_user_map("") == {}

    def test_single_pair(self):
        assert parse_alexa_user_map("amzn1.ask.account.A:42") == {"amzn1.ask.account.A": 42}

    def test_multiple_pairs_comma_and_newline(self):
        assert parse_alexa_user_map("a:1,\nb:2") == {"a": 1, "b": 2}

    def test_whitespace_tolerated(self):
        assert parse_alexa_user_map("  a : 1 ,  b : 2 ") == {"a": 1, "b": 2}

    def test_malformed_entries_skipped(self):
        # no colon, empty telegram id, non-int telegram id
        assert parse_alexa_user_map("noColon, a:, b:notanint, good:7") == {"good": 7}


# ── _timestamp_ok ──────────────────────────────────────────────────


class TestTimestampOk:
    def test_fresh_timestamp_accepted(self):
        now = datetime.now(timezone.utc).isoformat()
        assert alexa._timestamp_ok({"request": {"timestamp": now}})

    def test_fresh_timestamp_z_suffix_accepted(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert alexa._timestamp_ok({"request": {"timestamp": now}})

    def test_stale_timestamp_rejected(self):
        old = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
        assert not alexa._timestamp_ok({"request": {"timestamp": old}})

    def test_missing_timestamp_rejected(self):
        assert not alexa._timestamp_ok({"request": {}})

    def test_garbage_timestamp_rejected(self):
        assert not alexa._timestamp_ok({"request": {"timestamp": "not-a-date"}})


# ── _dispatch ──────────────────────────────────────────────────────


class TestDispatch:
    async def test_launch_request_keeps_session_open(self):
        resp = await alexa._dispatch(
            {"request": {"type": "LaunchRequest"}}, USER_MAP, 5.0, FakeAI(), FakeBot()
        )
        assert resp["response"]["shouldEndSession"] is False
        assert "reprompt" in resp["response"]

    async def test_session_ended_request_empty_response(self):
        resp = await alexa._dispatch(
            {"request": {"type": "SessionEndedRequest"}}, USER_MAP, 5.0, FakeAI(), FakeBot()
        )
        assert resp == {"version": "1.0", "response": {}}

    async def test_stop_intent(self):
        resp = await alexa._dispatch(
            _intent_payload(None, intent_name="AMAZON.StopIntent"),
            USER_MAP,
            5.0,
            FakeAI(),
            FakeBot(),
        )
        assert _speech(resp) == "Okay."

    async def test_help_intent_keeps_session_open(self):
        resp = await alexa._dispatch(
            _intent_payload(None, intent_name="AMAZON.HelpIntent"),
            USER_MAP,
            5.0,
            FakeAI(),
            FakeBot(),
        )
        assert resp["response"]["shouldEndSession"] is False

    async def test_catch_all_routes_query_to_agent(self):
        ai = FakeAI(reply="done")
        resp = await alexa._dispatch(
            _intent_payload("add milk to my list"), USER_MAP, 5.0, ai, FakeBot()
        )
        assert ai.calls == [(TELEGRAM_ID, "add milk to my list")]
        assert _speech(resp) == "done"

    async def test_empty_slot_asks_again(self):
        resp = await alexa._dispatch(_intent_payload(None), USER_MAP, 5.0, FakeAI(), FakeBot())
        assert "didn't catch" in _speech(resp).lower()
        assert resp["response"]["shouldEndSession"] is False

    async def test_unmapped_user_is_refused_with_speech(self):
        ai = FakeAI()
        resp = await alexa._dispatch(
            _intent_payload("hello", alexa_user_id="amzn1.ask.account.UNKNOWN"),
            USER_MAP,
            5.0,
            ai,
            FakeBot(),
        )
        assert ai.calls == []  # agent never invoked for an unmapped user
        assert "recognize" in _speech(resp).lower()

    async def test_unknown_request_type_returns_speech(self):
        resp = await alexa._dispatch(
            {"request": {"type": "WeirdRequest"}}, USER_MAP, 5.0, FakeAI(), FakeBot()
        )
        assert _speech(resp)  # a non-empty spoken response, not a crash


# ── _run_agent_with_deadline ───────────────────────────────────────


class TestRunAgentWithDeadline:
    async def test_fast_request_is_spoken(self):
        ai = FakeAI(reply="**quick** answer", delay=0.0)
        resp = await alexa._run_agent_with_deadline(ai, FakeBot(), TELEGRAM_ID, "q", 5.0)
        assert _speech(resp) == "quick answer"  # markdown stripped

    async def test_agent_error_is_spoken_not_raised(self):
        ai = FakeAI(raises=True)
        resp = await alexa._run_agent_with_deadline(ai, FakeBot(), TELEGRAM_ID, "q", 5.0)
        assert "went wrong" in _speech(resp).lower()

    async def test_slow_request_defers_and_finishes_in_background(self):
        # The pre-mortem's core failure mode: a slow request must NOT be
        # cancelled — it must finish and reach Telegram.
        ai = FakeAI(reply="the slow answer", delay=0.3)
        bot = FakeBot()
        resp = await alexa._run_agent_with_deadline(ai, bot, TELEGRAM_ID, "q", 0.05)

        # Alexa is told the answer is going to Telegram.
        assert "telegram" in _speech(resp).lower()
        # The agent task is still running, not cancelled.
        assert bot.sent == []

        await _drain_background_tasks()

        # The deferred request completed and was pushed to the right chat.
        assert len(bot.sent) == 1
        chat_id, text = bot.sent[0]
        assert chat_id == TELEGRAM_ID
        assert "the slow answer" in text
