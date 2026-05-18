"""Alexa custom-skill endpoint for Zarvis.

A second front-end onto the same agent the Telegram bot uses. Amazon transcribes
the user's speech and POSTs a signed request here; this module verifies the
signature with the official ask-sdk, maps the Alexa userId to an existing
Telegram user_id, and runs ``AIClient.chat()`` — the exact brain Telegram drives.

Latency: Alexa hangs up after ~8s. Requests that beat ``alexa_deadline`` are
spoken back; slower ones tell the user the answer is on its way to Telegram and
finish in the background, pushing the result via ``bot.send_message``.

The request handler never raises: every branch — bad signature, unmapped user,
agent error — returns a valid spoken Alexa response (reliability tenet 1).
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timezone

from aiohttp import web

from ask_sdk_webservice_support.verifier import RequestVerifier, VerificationException

logger = logging.getLogger(__name__)

# Reject requests whose timestamp drifts further than this from now (replay
# protection). Amazon's own tolerance for normal requests is 150s.
TIMESTAMP_TOLERANCE_SECONDS = 150

# Alexa's outputSpeech has an 8000-char ceiling for the whole response; cap
# spoken text well under it. The full reply still reaches Telegram on the slow
# path, so truncation here only ever affects very long fast-path answers.
MAX_SPEECH_CHARS = 6000

# ask-sdk's RequestVerifier does the security-critical work: fetch and validate
# the cert chain, then verify the body signature. It is stateless and caches
# certs internally, so a single module-level instance is correct.
_request_verifier = RequestVerifier()

# Strong references to in-flight background tasks so the event loop does not
# garbage-collect them before they finish (reliability tenet 3).
_background_tasks: set[asyncio.Task] = set()

_CODE_FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)


def strip_markdown(text: str) -> str:
    """Reduce the agent's Markdown reply to plain text suitable for speech.

    The agent is prompted to format with Markdown for Telegram; spoken output
    must not contain ``**``, ``#``, backticks, list markers, or link syntax.
    """
    if not text:
        return ""
    # Fenced code blocks — keep the inner code, drop the fences.
    text = _CODE_FENCE_RE.sub(lambda m: m.group(1), text)
    # Inline emphasis / code markers.
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"(?<!\w)\*([^*]+?)\*(?!\w)", r"\1", text)
    text = re.sub(r"(?<!\w)_([^_]+?)_(?!\w)", r"\1", text)
    text = re.sub(r"~~(.+?)~~", r"\1", text)
    # Links [label](url) -> label.
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", text)
    # Line-leading markers: headings, blockquotes, bullets, ordered-list numbers.
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*>\s?", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)
    # Horizontal rules.
    text = re.sub(r"^\s*([-*_])\1{2,}\s*$", "", text, flags=re.MULTILINE)
    # Collapse the blank-line runs the substitutions leave behind.
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _response(speech: str, *, end_session: bool = True, reprompt: str | None = None) -> dict:
    """Build an Alexa response envelope wrapping a plain-text spoken reply."""
    body: dict = {
        "version": "1.0",
        "response": {
            "outputSpeech": {"type": "PlainText", "text": speech[:MAX_SPEECH_CHARS]},
            "shouldEndSession": end_session,
        },
    }
    if reprompt:
        body["response"]["reprompt"] = {
            "outputSpeech": {"type": "PlainText", "text": reprompt[:MAX_SPEECH_CHARS]}
        }
    return body


def _extract_query_slot(intent: dict) -> str:
    """Pull the free-text value out of the catch-all intent's SearchQuery slot."""
    slots = intent.get("slots") or {}
    # The catch-all intent carries exactly one slot; take whichever holds a
    # value rather than hard-coding the slot name.
    for slot in slots.values():
        value = (slot or {}).get("value")
        if value:
            return value.strip()
    return ""


def _extract_alexa_user_id(payload: dict) -> str:
    """Read the Alexa userId, preferring context.System over the session copy."""
    ctx_user = payload.get("context", {}).get("System", {}).get("user", {}).get("userId", "")
    if ctx_user:
        return ctx_user
    return payload.get("session", {}).get("user", {}).get("userId", "")


def _extract_application_id(payload: dict) -> str:
    """Read the skill (application) id this request was addressed to."""
    ctx_app = (
        payload.get("context", {}).get("System", {}).get("application", {}).get("applicationId", "")
    )
    if ctx_app:
        return ctx_app
    return payload.get("session", {}).get("application", {}).get("applicationId", "")


def _timestamp_ok(payload: dict) -> bool:
    """Return True if the request timestamp is within the replay tolerance."""
    ts = payload.get("request", {}).get("timestamp", "")
    if not ts:
        return False
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    drift = abs((datetime.now(timezone.utc) - dt).total_seconds())
    return drift <= TIMESTAMP_TOLERANCE_SECONDS


async def _push_to_telegram(bot, telegram_user_id: int, reply: str) -> None:
    """Deliver a background (deadline-overrun) agent reply to the Telegram chat."""
    from src.bot.formatting import md_to_telegram_html

    try:
        await bot.send_message(
            chat_id=telegram_user_id,
            text=f"🎙️ <i>From Alexa:</i>\n\n{md_to_telegram_html(reply)}",
        )
        logger.info("alexa: pushed background result to Telegram user %d", telegram_user_id)
    except Exception:
        logger.exception(
            "alexa: failed to push background result to Telegram user %d", telegram_user_id
        )


def _schedule_telegram_followup(task: asyncio.Task, bot, telegram_user_id: int) -> None:
    """Once a deadline-overrun agent task finishes, push its reply to Telegram.

    The agent task is never cancelled — it is left running and this callback
    fires on its natural completion, so the user's request is never dropped.
    """
    _background_tasks.add(task)

    def _on_done(finished: asyncio.Task) -> None:
        _background_tasks.discard(finished)
        if finished.cancelled():
            return
        exc = finished.exception()
        if exc is not None:
            logger.error(
                "alexa: background agent run failed for user %d: %s",
                telegram_user_id,
                exc,
            )
            return
        push = asyncio.create_task(_push_to_telegram(bot, telegram_user_id, finished.result()))
        _background_tasks.add(push)
        push.add_done_callback(_background_tasks.discard)

    task.add_done_callback(_on_done)


async def _run_agent_with_deadline(
    ai_client, bot, telegram_user_id: int, query: str, deadline: float
) -> dict:
    """Run the agent under a deadline; speak the result or hand off to Telegram.

    Uses ``asyncio.wait`` (NOT ``asyncio.wait_for``): on timeout the task must
    survive, not be cancelled, so it can finish in the background and push its
    answer to Telegram.
    """
    task = asyncio.create_task(ai_client.chat(telegram_user_id, query))
    done, _pending = await asyncio.wait({task}, timeout=deadline)

    if task in done:
        try:
            reply = task.result()
        except Exception:
            logger.exception("alexa: agent failed for user %d", telegram_user_id)
            return _response("Sorry, something went wrong handling that.")
        return _response(strip_markdown(reply) or "Done.")

    logger.info("alexa: deadline exceeded, finishing in background for user %d", telegram_user_id)
    _schedule_telegram_followup(task, bot, telegram_user_id)
    return _response("That one's taking a while. I've sent the full answer to your Telegram chat.")


async def _dispatch(
    payload: dict, user_map: dict[str, int], deadline: float, ai_client, bot
) -> dict:
    """Route a verified Alexa request to a spoken response."""
    req = payload.get("request", {})
    req_type = req.get("type", "")

    if req_type == "LaunchRequest":
        return _response(
            "Zarvis here. What can I do for you?",
            end_session=False,
            reprompt="What would you like me to do?",
        )

    if req_type == "SessionEndedRequest":
        # Alexa speaks nothing for SessionEndedRequest; just acknowledge with 200.
        return {"version": "1.0", "response": {}}

    if req_type == "IntentRequest":
        intent = req.get("intent", {})
        intent_name = intent.get("name", "")

        if intent_name in ("AMAZON.StopIntent", "AMAZON.CancelIntent"):
            return _response("Okay.")
        if intent_name in ("AMAZON.HelpIntent", "AMAZON.FallbackIntent"):
            return _response(
                "Ask me to add a task, set a reminder, save a note, or anything "
                "else you'd tell your assistant. For example: ask Zarvis to remind "
                "me to call mom at six.",
                end_session=False,
                reprompt="What would you like me to do?",
            )

        query = _extract_query_slot(intent)
        if not query:
            return _response(
                "I didn't catch that. What would you like me to do?",
                end_session=False,
                reprompt="What would you like me to do?",
            )

        alexa_user_id = _extract_alexa_user_id(payload)
        telegram_user_id = user_map.get(alexa_user_id)
        if telegram_user_id is None:
            logger.warning("alexa: unmapped userId %s", alexa_user_id)
            return _response("I don't recognize this device. Ask the owner to add you to Zarvis.")

        return await _run_agent_with_deadline(ai_client, bot, telegram_user_id, query, deadline)

    logger.warning("alexa: unhandled request type %r", req_type)
    return _response("Sorry, I can't handle that kind of request.")


async def handle_alexa_request(request: web.Request) -> web.Response:
    """aiohttp handler for ``POST /alexa``.

    Verifies the request came from Amazon, then dispatches it. Verification
    failures return HTTP 4xx (the request is not a trustworthy Alexa request);
    every post-verification branch returns HTTP 200 with a spoken response.
    """
    app = request.app
    skill_id: str = app["alexa_skill_id"]
    user_map: dict[str, int] = app["alexa_user_map"]
    deadline: float = app["alexa_deadline"]
    ai_client = app["ai_client"]
    bot = app["bot"]

    try:
        body_str = (await request.read()).decode("utf-8")
    except Exception:
        logger.warning("alexa: could not read request body")
        return web.json_response(_response("Sorry, I couldn't read that request."), status=400)

    # 1. Signature + cert verification — the security-critical step. Run off the
    #    event loop: ask-sdk's verifier fetches the cert chain synchronously.
    sig_headers = {
        "Signature": request.headers.get("Signature", ""),
        "SignatureCertChainUrl": request.headers.get("SignatureCertChainUrl", ""),
    }
    try:
        await asyncio.to_thread(_request_verifier.verify, sig_headers, body_str, None)
    except VerificationException as exc:
        logger.warning("alexa: signature verification failed: %s", exc)
        return web.json_response(_response("Sorry, I couldn't verify that request."), status=400)
    except Exception:
        logger.exception("alexa: unexpected error during signature verification")
        return web.json_response(_response("Sorry, something went wrong."), status=400)

    # 2. Parse the (now trusted) body.
    try:
        payload = json.loads(body_str)
    except (ValueError, TypeError):
        logger.warning("alexa: request body is not valid JSON")
        return web.json_response(_response("Sorry, I couldn't read that request."), status=400)

    # 3. Replay protection.
    if not _timestamp_ok(payload):
        logger.warning("alexa: request timestamp outside tolerance")
        return web.json_response(_response("Sorry, that request looks stale."), status=400)

    # 4. Skill-id check — reject requests signed by Amazon but for another skill.
    if skill_id:
        app_id = _extract_application_id(payload)
        if app_id != skill_id:
            logger.warning("alexa: unknown skill id %r", app_id)
            return web.json_response(_response("Sorry, this request isn't for me."), status=400)

    # 5. Dispatch — from here every outcome is a spoken HTTP 200.
    try:
        result = await _dispatch(payload, user_map, deadline, ai_client, bot)
    except Exception:
        logger.exception("alexa: unhandled error dispatching request")
        result = _response("Sorry, something went wrong on my end.")
    return web.json_response(result)
