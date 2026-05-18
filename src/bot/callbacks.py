"""Callback query handlers for inline keyboard button presses."""

import html
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Router
from aiogram.types import CallbackQuery

from src.storage.tasks import TasksDB

logger = logging.getLogger(__name__)

callback_router = Router()


@callback_router.callback_query(lambda c: c.data == "dismiss")
async def handle_dismiss(callback: CallbackQuery) -> None:
    """Remove the inline keyboard."""
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer()


@callback_router.callback_query(lambda c: c.data and c.data.startswith("task_done:"))
async def handle_task_done(callback: CallbackQuery, tasks_db: TasksDB) -> None:
    """Mark a task as done via inline button."""
    user_id = callback.from_user.id if callback.from_user else 0
    task_id = int(callback.data.split(":")[1])

    result = await tasks_db.complete_task(user_id, task_id)
    if result:
        await callback.answer(f"\u2713 Done: {result['title']}")
        # Update the button text to show it's done
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    else:
        await callback.answer("Task not found.", show_alert=True)


@callback_router.callback_query(lambda c: c.data and c.data.startswith("task_del:"))
async def handle_task_delete(callback: CallbackQuery, tasks_db: TasksDB) -> None:
    """Delete a task via inline button."""
    user_id = callback.from_user.id if callback.from_user else 0
    task_id = int(callback.data.split(":")[1])

    deleted = await tasks_db.delete_task(user_id, task_id)
    if deleted:
        await callback.answer("Deleted.")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    else:
        await callback.answer("Task not found.", show_alert=True)


@callback_router.callback_query(lambda c: c.data and c.data.startswith("task_snooze:"))
async def handle_task_snooze(callback: CallbackQuery, tasks_db: TasksDB) -> None:
    """Snooze a task by pushing its due date 1 day forward."""
    user_id = callback.from_user.id if callback.from_user else 0
    task_id = int(callback.data.split(":")[1])

    new_due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    result = await tasks_db.update_task(user_id, task_id, due_date=new_due)
    if result:
        await callback.answer("\u23f1 Snoozed 1 day.")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    else:
        await callback.answer("Task not found.", show_alert=True)


@callback_router.callback_query(lambda c: c.data and c.data.startswith("shop_check:"))
async def handle_shop_check(callback: CallbackQuery, tasks_db: TasksDB) -> None:
    """Mark a shopping list item as purchased (done)."""
    user_id = callback.from_user.id if callback.from_user else 0
    task_id = int(callback.data.split(":")[1])

    result = await tasks_db.complete_task(user_id, task_id)
    if result:
        await callback.answer(f"\u2713 Got it: {result['title']}")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    else:
        await callback.answer("Item not found.", show_alert=True)


@callback_router.callback_query(lambda c: c.data and c.data.startswith("edit:"))
async def handle_edit_prompt(callback: CallbackQuery) -> None:
    """Prompt the user to type their edit."""
    parts = callback.data.split(":")
    entity_type = parts[1] if len(parts) > 1 else "item"
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"Type your edit for this {html.escape(entity_type)} and I'll update it."
        )


@callback_router.callback_query(lambda c: c.data and c.data.startswith("addmore:"))
async def handle_add_more(callback: CallbackQuery) -> None:
    """Prompt the user to add another item."""
    parts = callback.data.split(":")
    entity_type = parts[1] if len(parts) > 1 else "item"
    await callback.answer()
    if callback.message:
        await callback.message.answer(f"Go ahead, tell me the next {html.escape(entity_type)}.")


@callback_router.callback_query(lambda c: c.data == "profile_update")
async def handle_profile_update(callback: CallbackQuery) -> None:
    """Prompt the user to update their profile info."""
    await callback.answer()
    if callback.message:
        await callback.message.answer("What would you like to update? Just tell me.")
