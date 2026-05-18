"""Inline and reply keyboard builders for Telegram bot responses."""

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


# --- Task keyboards ---

def task_actions_keyboard(task_id: int) -> InlineKeyboardMarkup:
    """Buttons for a single task: Done / Snooze 1h / Delete."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="\u2713 Done", callback_data=f"task_done:{task_id}"),
        InlineKeyboardButton(text="\u23f1 Snooze", callback_data=f"task_snooze:{task_id}"),
        InlineKeyboardButton(text="\u2717 Delete", callback_data=f"task_del:{task_id}"),
    ]])


def task_list_keyboard(tasks: list[dict]) -> InlineKeyboardMarkup:
    """One row per task with Done and Delete buttons."""
    rows = []
    for t in tasks[:10]:  # limit to 10 to stay within Telegram limits
        tid = t["id"]
        label = t["title"][:20]
        rows.append([
            InlineKeyboardButton(text=f"\u2713 {label}", callback_data=f"task_done:{tid}"),
            InlineKeyboardButton(text="\u2717", callback_data=f"task_del:{tid}"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# --- Shopping list keyboards ---

def shopping_list_keyboard(items: list[dict]) -> InlineKeyboardMarkup:
    """Each shopping item gets a check-off button."""
    rows = []
    for item in items[:15]:
        tid = item["id"]
        label = item["title"][:30]
        rows.append([
            InlineKeyboardButton(
                text=f"\u2610 {label}",
                callback_data=f"shop_check:{tid}",
            ),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# --- Post-save keyboards ---

def after_save_keyboard(entity_type: str, entity_id: int) -> InlineKeyboardMarkup:
    """Shown after saving a note or task: Edit / Add more / Done."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="\u270f Edit", callback_data=f"edit:{entity_type}:{entity_id}"),
        InlineKeyboardButton(text="+ Add more", callback_data=f"addmore:{entity_type}"),
        InlineKeyboardButton(text="\u2713 Done", callback_data="dismiss"),
    ]])


# --- Profile / info keyboards ---

def profile_update_keyboard() -> InlineKeyboardMarkup:
    """Shown when displaying profile/preference info."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="\u270f Update", callback_data="profile_update"),
        InlineKeyboardButton(text="\u2713 OK", callback_data="dismiss"),
    ]])


# --- Generic dismiss ---

def dismiss_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="\u2713 OK", callback_data="dismiss"),
    ]])


# ===================================================================
# Reply keyboards — persistent quick-action buttons above the input
# ===================================================================

def main_reply_keyboard() -> ReplyKeyboardMarkup:
    """Default quick-action keyboard shown after /start or greetings."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Add task"), KeyboardButton(text="Shopping list")],
            [KeyboardButton(text="Show tasks"), KeyboardButton(text="Save idea")],
            [KeyboardButton(text="My reminders"), KeyboardButton(text="Search notes")],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
        input_field_placeholder="Or just type anything...",
    )


def after_list_reply_keyboard() -> ReplyKeyboardMarkup:
    """Shown after displaying a list (tasks, shopping, notes)."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Add item"), KeyboardButton(text="Clear done")],
            [KeyboardButton(text="Show tasks"), KeyboardButton(text="Shopping list")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
        input_field_placeholder="Or type something else...",
    )
