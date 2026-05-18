"""Export user data (notes, tasks, conversation history) as JSON or Markdown."""

import json
import logging
from datetime import datetime, timezone

from src.storage import NotesDB
from src.storage.learning import LearningDB
from src.storage.reminders import RemindersDB
from src.storage.tasks import TasksDB

logger = logging.getLogger(__name__)


async def export_user_data(
    user_id: int,
    notes_db: NotesDB,
    tasks_db: TasksDB,
    reminders_db: RemindersDB,
    learning_db: LearningDB,
    fmt: str = "json",
) -> tuple[str, str]:
    """Export all user data. Returns (content, filename)."""
    notes = await notes_db.list_notes(user_id, limit=1000)
    tasks = await tasks_db.list_tasks(user_id, limit=1000)
    reminders = await reminders_db.list_reminders(user_id, limit=1000)
    summaries = await learning_db.get_recent_summaries(user_id, limit=100)
    preferences = await learning_db.get_all_preferences(user_id)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    if fmt == "markdown":
        return _to_markdown(notes, tasks, reminders, summaries, preferences, now), f"export_{now}.md"
    return _to_json(notes, tasks, reminders, summaries, preferences, now), f"export_{now}.json"


def _to_json(
    notes: list, tasks: list, reminders: list, summaries: list, preferences: dict, date: str
) -> str:
    data = {
        "exported_at": date,
        "notes": notes,
        "tasks": tasks,
        "reminders": reminders,
        "conversation_summaries": summaries,
        "preferences": preferences,
    }
    return json.dumps(data, indent=2, default=str)


def _to_markdown(
    notes: list, tasks: list, reminders: list, summaries: list, preferences: dict, date: str
) -> str:
    lines = [f"# Personal Assistant Export — {date}\n"]

    # Notes
    lines.append("## Notes\n")
    if notes:
        for n in notes:
            title = n.get("title") or "(untitled)"
            tags = f" `{n['tags']}`" if n.get("tags") else ""
            lines.append(f"### {title}{tags}\n")
            lines.append(f"{n['content']}\n")
            lines.append(f"*Created: {n['created_at']}*\n")
    else:
        lines.append("No notes saved.\n")

    # Tasks
    lines.append("## Tasks\n")
    if tasks:
        for t in tasks:
            status_icon = {"todo": "[ ]", "in_progress": "[~]", "done": "[x]"}.get(t["status"], "[ ]")
            priority = f" ({t['priority']})" if t["priority"] != "medium" else ""
            due = f" — due {t['due_date'][:10]}" if t.get("due_date") else ""
            lines.append(f"- {status_icon} **{t['title']}**{priority}{due}")
            if t.get("description"):
                lines.append(f"  {t['description']}")
        lines.append("")
    else:
        lines.append("No tasks saved.\n")

    # Reminders
    lines.append("## Active Reminders\n")
    if reminders:
        for r in reminders:
            recur = f" (recurring: {r['recurrence']})" if r.get("recurrence") else ""
            lines.append(f"- {r['message']} — {r['trigger_at'][:16]}{recur}")
        lines.append("")
    else:
        lines.append("No active reminders.\n")

    # Conversation history
    lines.append("## Conversation Summaries\n")
    if summaries:
        for s in summaries:
            lines.append(f"- **{s['created_at'][:10]}**: {s['summary']}")
        lines.append("")
    else:
        lines.append("No conversation history.\n")

    # Preferences
    lines.append("## Preferences\n")
    if preferences:
        for k, v in preferences.items():
            lines.append(f"- **{k}**: {v}")
        lines.append("")
    else:
        lines.append("No preferences saved.\n")

    return "\n".join(lines)
