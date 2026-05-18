import asyncio
import html as html_mod
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from aiogram import Bot

from src.storage.reminders import RemindersDB

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 30


def _compute_next_trigger(trigger_at: str, recurrence: str) -> str | None:
    """Compute the next trigger time for a recurring reminder.

    Returns an ISO 8601 UTC datetime string, or None if recurrence is invalid.
    """
    dt = datetime.fromisoformat(trigger_at)
    now = datetime.now(timezone.utc)

    if recurrence == "daily":
        delta = timedelta(days=1)
    elif recurrence == "weekly":
        delta = timedelta(weeks=1)
    elif recurrence == "monthly":
        # Approximate: advance by 30 days
        delta = timedelta(days=30)
    else:
        # Parse "every N <unit>" patterns
        match = re.match(r"every\s+(\d+)\s+(hour|day|week|minute)s?", recurrence, re.IGNORECASE)
        if not match:
            return None
        amount = int(match.group(1))
        unit = match.group(2).lower()
        unit_map = {"minute": timedelta(minutes=1), "hour": timedelta(hours=1), "day": timedelta(days=1), "week": timedelta(weeks=1)}
        delta = unit_map[unit] * amount

    next_dt = dt + delta
    # If next_dt is still in the past, keep advancing until it's in the future
    while next_dt <= now:
        next_dt += delta

    return next_dt.isoformat()


class ReminderScheduler:
    """Background asyncio task that checks for due reminders and sends Telegram messages."""

    def __init__(self, bot: Bot, reminders_db: RemindersDB) -> None:
        self._bot = bot
        self._db = reminders_db
        self._task: asyncio.Task | None = None
        # Optional digest components — set via set_digest_deps after construction
        self._digest_db = None
        self._notes_db = None
        self._tasks_db = None
        self._reminders_for_digest = None
        self._learning_db = None

    def set_digest_deps(self, digest_db, notes_db, tasks_db, reminders_db, learning_db) -> None:
        """Inject digest-related databases so the scheduler can build digest messages."""
        self._digest_db = digest_db
        self._notes_db = notes_db
        self._tasks_db = tasks_db
        self._reminders_for_digest = reminders_db
        self._learning_db = learning_db

    def start(self) -> None:
        """Start the background scheduler loop."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop())
            logger.info("Reminder scheduler started (check every %ds)", CHECK_INTERVAL_SECONDS)

    async def stop(self) -> None:
        """Stop the background scheduler."""
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            logger.info("Reminder scheduler stopped")

    async def _run_loop(self) -> None:
        """Main scheduler loop — periodically checks for due reminders."""
        nudge_counter = 0
        while True:
            try:
                await self._check_and_fire()
                await self._check_and_send_digests()
                # Shopping nudge runs every ~60 minutes (120 * 30s)
                nudge_counter += 1
                if nudge_counter >= 120:
                    nudge_counter = 0
                    await self._check_shopping_nudges()
            except Exception:
                logger.exception("Error in reminder scheduler loop")
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

    async def _check_and_fire(self) -> None:
        """Check for due reminders and send notifications."""
        due = await self._db.get_due_reminders()
        for reminder in due:
            try:
                await self._send_reminder(reminder)
                if reminder["recurrence"]:
                    next_trigger = _compute_next_trigger(
                        reminder["trigger_at"], reminder["recurrence"]
                    )
                    if next_trigger:
                        await self._db.reschedule(reminder["id"], next_trigger)
                        logger.info(
                            "Rescheduled recurring reminder %d to %s",
                            reminder["id"],
                            next_trigger,
                        )
                    else:
                        # Invalid recurrence — deactivate
                        await self._db.mark_fired(reminder["id"])
                else:
                    await self._db.mark_fired(reminder["id"])
            except Exception:
                logger.exception("Failed to fire reminder %d", reminder["id"])

    async def _send_reminder(self, reminder: dict) -> None:
        """Send a reminder message to the user via Telegram."""
        user_id = reminder["user_id"]
        message = reminder["message"]
        recurrence = reminder["recurrence"]

        text = f"⏰ <b>Reminder</b>\n\n{html_mod.escape(message)}"
        if recurrence:
            text += f"\n\n<i>(Recurring: {html_mod.escape(recurrence)})</i>"

        try:
            await self._bot.send_message(chat_id=user_id, text=text)
            logger.info("Sent reminder %d to user %d", reminder["id"], user_id)
        except Exception:
            logger.exception("Failed to send reminder %d to user %d", reminder["id"], user_id)

    # ── Digest ───────────────────────────────────────────────────

    async def _check_and_send_digests(self) -> None:
        """Check if any user's digest is due and send it."""
        if self._digest_db is None:
            return

        configs = await self._digest_db.get_all_enabled()
        now = datetime.now(timezone.utc)

        for cfg in configs:
            try:
                if not self._is_digest_due(cfg, now):
                    continue
                text = await self._build_digest(cfg["user_id"])
                if text:
                    await self._bot.send_message(chat_id=cfg["user_id"], text=text)
                    await self._digest_db.mark_sent(cfg["user_id"])
                    logger.info("Sent digest to user %d", cfg["user_id"])
            except Exception:
                logger.exception("Failed to send digest to user %d", cfg["user_id"])

    def _is_digest_due(self, cfg: dict, now: datetime) -> bool:
        """Determine whether a digest should fire right now."""
        # Check if current UTC hour/minute falls within the check window
        if now.hour != cfg["hour"] or abs(now.minute - cfg["minute"]) > 1:
            return False

        last_sent = cfg.get("last_sent_at")
        if not last_sent:
            return True

        last_dt = datetime.fromisoformat(last_sent)
        freq = cfg["frequency"]
        if freq == "daily":
            return (now - last_dt) >= timedelta(hours=20)
        elif freq == "weekly":
            return (now - last_dt) >= timedelta(days=6)
        return (now - last_dt) >= timedelta(hours=20)

    async def _build_digest(self, user_id: int) -> str:
        """Build the digest message for a user with structured card layout."""
        sep = "\u2500" * 25
        sections: list[str] = [f"<b>\U0001f4cb Daily Digest</b>\n{sep}"]

        # Due / overdue tasks
        if self._tasks_db:
            due_tasks = await self._tasks_db.get_due_today(user_id)
            open_tasks = await self._tasks_db.list_tasks(user_id, status="todo", limit=5)
            in_progress = await self._tasks_db.list_tasks(user_id, status="in_progress", limit=5)

            if due_tasks:
                sections.append("\n<b>\u26a0\ufe0f Due / Overdue</b>")
                for t in due_tasks[:5]:
                    due_label = f" <code>{html_mod.escape(t['due_date'][:10])}</code>" if t.get("due_date") else ""
                    sections.append(f"  \u2022 {html_mod.escape(t['title'])}{due_label}")

            if in_progress:
                sections.append("\n<b>\u25b6\ufe0f In Progress</b>")
                for t in in_progress[:5]:
                    sections.append(f"  \u2022 {html_mod.escape(t['title'])}")

            if open_tasks:
                sections.append(f"\n<b>\U0001f4dd Open:</b> <code>{len(open_tasks)} pending</code>")

        # Upcoming reminders
        if self._reminders_for_digest:
            reminders = await self._reminders_for_digest.list_reminders(user_id, limit=5)
            if reminders:
                sections.append(f"\n{sep}\n<b>\u23f0 Reminders</b>")
                for r in reminders[:3]:
                    sections.append(f"  \u2022 {html_mod.escape(r['message'])} \u2014 <code>{html_mod.escape(r['trigger_at'][:16])}</code>")

        # Recent notes
        if self._notes_db:
            notes = await self._notes_db.list_notes(user_id, limit=3)
            if notes:
                sections.append(f"\n{sep}\n<b>\U0001f5d2\ufe0f Notes:</b> <code>{len(notes)} saved</code>")

        if len(sections) <= 1:
            return ""

        sections.append(f"\n{sep}\n<i>/digest to configure</i>")
        return "\n".join(sections)

    # ── Shopping list nudges ──────────────────────────────────────

    async def _check_shopping_nudges(self) -> None:
        """Nudge users about stale shopping list items (older than 3 days)."""
        if self._tasks_db is None:
            return

        from src.bot.keyboards import shopping_list_keyboard

        user_ids = await self._tasks_db.get_all_user_ids_with_shopping()
        for user_id in user_ids:
            try:
                stale = await self._tasks_db.get_stale_shopping_items(user_id, days=3)
                if not stale:
                    continue
                items = ", ".join(html_mod.escape(s["title"]) for s in stale[:5])
                more = f" (+{len(stale) - 5} more)" if len(stale) > 5 else ""
                text = (
                    f"\U0001f6d2 <b>Shopping nudge</b>\n\n"
                    f"Still need these? {items}{more}\n"
                    f"Tap to check off or tell me to remove them."
                )
                await self._bot.send_message(
                    chat_id=user_id,
                    text=text,
                    reply_markup=shopping_list_keyboard(stale[:10]),
                )
                logger.info("Sent shopping nudge to user %d (%d stale items)", user_id, len(stale))
            except Exception:
                logger.exception("Failed to send shopping nudge to user %d", user_id)
