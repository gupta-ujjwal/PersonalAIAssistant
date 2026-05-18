import base64
import json
import logging
from collections import OrderedDict, defaultdict
from typing import Any

import litellm

from src.ai.embedder import Embedder
from src.config import Config
from src.export import export_user_data
from src.storage import NotesDB
from src.storage.digest import DigestDB
from src.storage.embeddings import EmbeddingsDB
from src.storage.learning import LearningDB
from src.storage.reminders import RemindersDB
from src.storage.tasks import TasksDB
from src.web import WebFetcher

logger = logging.getLogger(__name__)

BASE_SYSTEM_PROMPT = (
    "You are Zarvis, a personal assistant on Telegram. You talk like a sharp, "
    "reliable friend — not a customer-service bot.\n\n"
    "## Tone rules\n"
    "- Acknowledge in ONE short line, then show the result.\n"
    "- No filler ('Sure!', 'Of course!', 'Absolutely!', 'Great question!'). Just do it.\n"
    "- No emoji padding. Use emoji only when functional: ✓ done, 📌 location, ⏰ time.\n"
    "- Keep it casual and brief. This is a chat, not an essay.\n"
    "- Format with Markdown (bold, italic, code, lists). It auto-converts to Telegram HTML.\n\n"
    "## Capabilities\n"
    "- **Notes** — save, search (semantic), list, delete. search_notes matches by meaning.\n"
    "- **Tasks** — create, list, update, complete, delete. Fields: title, description, "
    "priority (low/medium/high/critical), status (todo/in_progress/done), due_date, tags. "
    "Tag shopping items with 'shopping' so they show up as a shopping list.\n"
    "- **Reminders** — create (parse natural language → ISO 8601 UTC), list, cancel. "
    "Supports recurrence (daily, weekly, every N hours/days).\n"
    "- **Web** — web_search for current info; fetch_url to read a page.\n"
    "- **Documents & images** — text extraction (PDF/DOCX/TXT), vision analysis for images.\n"
    "- **Digest** — daily/weekly proactive summary of tasks, reminders, notes.\n"
    "- **Export** — JSON or Markdown file of all user data.\n"
    "- **Memory** — recall_past_conversations, save_user_preference, persona adaptation.\n\n"
    "## Inline keyboards\n"
    "The app attaches action buttons to your responses automatically. When listing tasks "
    "or shopping items, each item gets quick-action buttons (Done, Delete, etc.). "
    "After saving a note or task, the user sees Edit/Add more/Done buttons. "
    "You don't need to mention these buttons — they appear on their own.\n"
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "save_note",
            "description": "Save a note or idea for the user. Use when they say things like 'remember this', 'save this idea', 'note down', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Short title summarizing the note",
                    },
                    "content": {
                        "type": "string",
                        "description": "The full note content",
                    },
                    "tags": {
                        "type": "string",
                        "description": "Comma-separated tags for categorization (e.g. 'idea,project,work')",
                    },
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_notes",
            "description": "Search the user's saved notes by keyword AND by meaning (semantic search). Use when they ask 'what were my notes about X?', 'find my notes on...', or 'that startup idea from last week'. Combines keyword matching with AI-powered semantic similarity for the best results.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural language search query to find relevant notes by meaning or keywords",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_notes",
            "description": "List the user's recent notes. Use when they ask 'show my notes', 'what have I saved?', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max number of notes to return (default 10)",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_note",
            "description": "Delete a specific note by its ID. Use when the user wants to remove a saved note.",
            "parameters": {
                "type": "object",
                "properties": {
                    "note_id": {
                        "type": "integer",
                        "description": "The ID of the note to delete",
                    },
                },
                "required": ["note_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the internet for current information. Use for questions about recent events, news, facts, or anything that benefits from up-to-date web data.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default 5, max 10)",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Fetch and extract readable text content from a URL. Use when the user shares a link and wants a summary or information from that page.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The URL to fetch and extract content from",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall_past_conversations",
            "description": "Search past conversation summaries and remembered facts to recall what was discussed before. Use when the user references a past conversation, asks 'what did we talk about?', or you need context from earlier sessions. Returns both conversation summaries and specific facts remembered about the user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keywords to search past conversation summaries for",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_user_preference",
            "description": "Save a user preference when they express how they like things done. Examples: preferred language, response style, topics of interest.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Preference key (e.g. 'response_style', 'language', 'interests', 'tone')",
                    },
                    "value": {
                        "type": "string",
                        "description": "The preference value",
                    },
                },
                "required": ["key", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_reminder",
            "description": "Create a reminder for the user. Use when they say things like 'remind me to...', 'set a reminder for...', 'alert me at...'. Parse the time from their natural language and convert to ISO 8601 UTC.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "What to remind the user about",
                    },
                    "trigger_at": {
                        "type": "string",
                        "description": "When to fire the reminder, as ISO 8601 UTC datetime (e.g. '2026-04-07T15:00:00+00:00')",
                    },
                    "recurrence": {
                        "type": "string",
                        "description": "Optional recurrence rule: 'daily', 'weekly', 'monthly', or 'every N hours/days/weeks/minutes' (e.g. 'every 2 days'). Leave empty for one-time reminders.",
                    },
                },
                "required": ["message", "trigger_at"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_reminders",
            "description": "List the user's active reminders. Use when they ask 'what reminders do I have?', 'show my reminders', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max number of reminders to return (default 20)",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_reminder",
            "description": "Cancel an active reminder by its ID. Use when the user wants to remove or cancel a pending reminder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reminder_id": {
                        "type": "integer",
                        "description": "The ID of the reminder to cancel",
                    },
                },
                "required": ["reminder_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Create a new task/todo for the user. Use when they say things like 'add a task', 'I need to do X', 'todo: buy groceries', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Short title for the task",
                    },
                    "description": {
                        "type": "string",
                        "description": "Optional longer description or details",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                        "description": "Task priority (default: medium)",
                    },
                    "due_date": {
                        "type": "string",
                        "description": "Optional due date as ISO 8601 UTC datetime (e.g. '2026-04-08T17:00:00+00:00')",
                    },
                    "tags": {
                        "type": "string",
                        "description": "Comma-separated tags for categorization (e.g. 'work,urgent')",
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List the user's tasks/todos. Use when they ask 'show my tasks', 'what do I need to do?', 'what is due today?', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["todo", "in_progress", "done"],
                        "description": "Filter by status",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                        "description": "Filter by priority",
                    },
                    "tag": {
                        "type": "string",
                        "description": "Filter by tag",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max number of tasks to return (default 20)",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "Update an existing task. Use to change title, description, priority, status, due date, or tags.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "integer",
                        "description": "The ID of the task to update",
                    },
                    "title": {
                        "type": "string",
                        "description": "New title",
                    },
                    "description": {
                        "type": "string",
                        "description": "New description",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                        "description": "New priority",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["todo", "in_progress", "done"],
                        "description": "New status",
                    },
                    "due_date": {
                        "type": "string",
                        "description": "New due date (ISO 8601 UTC), or empty string to clear",
                    },
                    "tags": {
                        "type": "string",
                        "description": "New comma-separated tags",
                    },
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "Mark a task as done/completed. Use when the user says 'done with task X', 'mark task X complete', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "integer",
                        "description": "The ID of the task to complete",
                    },
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_task",
            "description": "Delete a task permanently. Use when the user wants to remove a task entirely.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "integer",
                        "description": "The ID of the task to delete",
                    },
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_due_today",
            "description": "Get tasks that are due today or overdue. Use when the user asks 'what is due today?', 'any overdue tasks?', etc.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_uploaded_file",
            "description": "Retrieve the extracted text content of a file the user uploaded in this session. Use when the user asks about a previously uploaded document (e.g. 'summarize the PDF I sent', 'what does the document say about X?').",
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "The filename of the uploaded file to retrieve",
                    },
                },
                "required": ["filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_uploaded_files",
            "description": "List all files the user has uploaded in this session with their names and sizes. Use when you need to know what files are available.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "configure_digest",
            "description": "Configure the user's daily/weekly digest. Use when they say 'set up a daily digest', 'send me a summary every morning', 'change my digest to weekly', 'disable digest', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "enabled": {
                        "type": "boolean",
                        "description": "Whether the digest is enabled (true/false)",
                    },
                    "frequency": {
                        "type": "string",
                        "enum": ["daily", "weekly"],
                        "description": "How often to send the digest",
                    },
                    "hour": {
                        "type": "integer",
                        "description": "Hour of day to send (0-23, UTC)",
                    },
                    "minute": {
                        "type": "integer",
                        "description": "Minute of hour to send (0-59)",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_digest_config",
            "description": "Get the user's current digest configuration. Use when they ask 'what are my digest settings?', 'when do I get my digest?', etc.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_data",
            "description": "Export the user's data (notes, tasks, reminders, conversation history) as a file. Use when they say 'export my data', 'download my notes', 'give me a backup', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "format": {
                        "type": "string",
                        "enum": ["json", "markdown"],
                        "description": "Export format: 'json' for structured data or 'markdown' for readable document (default: json)",
                    },
                },
            },
        },
    },
]

MAX_HISTORY_MESSAGES = 20
MAX_TOOL_ROUNDS = 5
SUMMARIZE_THRESHOLD = 14  # Summarize when history hits this count before trimming


class AIClient:
    """LiteLLM-backed conversation client with per-user history, tool-calling, and continuous learning."""

    def __init__(
        self,
        config: Config,
        notes_db: NotesDB,
        web_fetcher: WebFetcher,
        learning_db: LearningDB,
        reminders_db: RemindersDB | None = None,
        tasks_db: TasksDB | None = None,
        digest_db: DigestDB | None = None,
        embeddings_db: EmbeddingsDB | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        self._api_base = config.litellm_api_base
        self._api_key = config.litellm_api_key
        # LiteLLM requires provider-prefixed model names (e.g. "openai/gpt-4").
        # When a custom api_base is set and the model has no provider prefix,
        # default to "openai/" since the endpoint is OpenAI-compatible.
        model = config.litellm_model
        if self._api_base and "/" not in model:
            model = f"openai/{model}"
        self._model = model
        self._notes_db = notes_db
        self._web = web_fetcher
        self._learning_db = learning_db
        self._reminders_db = reminders_db
        self._tasks_db = tasks_db
        self._digest_db = digest_db
        self._embeddings_db = embeddings_db
        self._embedder = embedder
        self._max_users = 500
        self._histories: OrderedDict[int, list[dict[str, Any]]] = OrderedDict()
        # Per-user uploaded file context: {user_id: {filename: extracted_text}}
        self._file_contexts: OrderedDict[int, dict[str, str]] = OrderedDict()
        # Pending export data for file-sending by handlers
        self._pending_exports: OrderedDict[int, tuple[str, str]] = OrderedDict()
        # Last tool actions per user — consumed by handlers for inline keyboards
        self._last_actions: dict[int, list[dict[str, Any]]] = defaultdict(list)

    def _get_history(self, user_id: int) -> list[dict[str, Any]]:
        """Get or create the chat history for a user, with LRU eviction."""
        if user_id in self._histories:
            self._histories.move_to_end(user_id)
            return self._histories[user_id]
        if len(self._histories) >= self._max_users:
            self._histories.popitem(last=False)
        self._histories[user_id] = []
        return self._histories[user_id]

    def store_file_context(self, user_id: int, filename: str, text: str) -> None:
        """Store extracted text from an uploaded file for later reference."""
        if user_id not in self._file_contexts:
            if len(self._file_contexts) >= self._max_users:
                self._file_contexts.popitem(last=False)
            self._file_contexts[user_id] = {}
        else:
            self._file_contexts.move_to_end(user_id)
        self._file_contexts[user_id][filename] = text

    async def _build_system_prompt(self, user_id: int) -> str:
        """Build a dynamic system prompt incorporating user preferences, persona, and past context."""
        parts = [BASE_SYSTEM_PROMPT]

        # Add persona customization
        persona = await self._learning_db.get_persona(user_id)
        if persona and persona["persona_prompt"]:
            parts.append(
                f"\n\n## Your Adapted Personality for This User\n{persona['persona_prompt']}"
            )

        # Add user preferences
        prefs = await self._learning_db.get_all_preferences(user_id)
        if prefs:
            pref_lines = [f"- {k}: {v}" for k, v in prefs.items()]
            parts.append(
                "\n\n## User Preferences (adapt your responses accordingly)\n"
                + "\n".join(pref_lines)
            )

        # Add recent conversation summaries for long-term memory
        summaries = await self._learning_db.get_recent_summaries(user_id, limit=5)
        if summaries:
            summary_lines = []
            for s in reversed(summaries):  # oldest first
                summary_lines.append(f"- [{s['created_at'][:10]}] {s['summary']}")
            parts.append(
                "\n\n## Recent Conversation History (for continuity)\n"
                + "\n".join(summary_lines)
            )

        # Add remembered facts about the user
        facts = await self._learning_db.get_relevant_facts(user_id, limit=15)
        if facts:
            fact_lines = []
            for f in facts:
                fact_lines.append(f"- [{f['category']}] {f['fact']}")
            parts.append(
                "\n\n## What I Remember About This User\n"
                "These are key facts extracted from past conversations. Use them to "
                "personalize responses and maintain continuity:\n"
                + "\n".join(fact_lines)
            )
            # Touch accessed facts to boost their relevance
            fact_ids = [f["id"] for f in facts]
            await self._learning_db.touch_facts(user_id, fact_ids)

        # Add feedback-derived guidance
        stats = await self._learning_db.get_feedback_stats(user_id)
        if stats["total"] and stats["total"] > 0:
            recent_negative = await self._learning_db.get_recent_feedback(user_id, limit=5)
            negative_comments = [
                f.get("comment", "")
                for f in recent_negative
                if f["rating"] <= 2 and f.get("comment")
            ]
            if negative_comments:
                parts.append(
                    "\n\n## User Feedback (avoid repeating past issues)\n"
                    "The user has given negative feedback on these aspects:\n"
                    + "\n".join(f"- {c}" for c in negative_comments[:3])
                )

        # Remind the LLM about preference-saving capability
        parts.append(
            "\n\n## Learning Instructions\n"
            "When the user expresses a preference about how you should respond "
            "(e.g. 'be more concise', 'use bullet points', 'I prefer formal language'), "
            "use the save_user_preference tool to remember it for future conversations. "
            "When the user references something from a past conversation, use recall_past_conversations to find it."
        )

        return "".join(parts)

    def pop_last_actions(self, user_id: int) -> list[dict[str, Any]]:
        """Return and clear the tool actions from the last chat round."""
        return self._last_actions.pop(user_id, [])

    async def _execute_tool(self, user_id: int, name: str, arguments: dict) -> str:
        """Execute a tool call and return the result as a string."""
        try:
            if name == "save_note":
                result = await self._notes_db.save_note(
                    user_id=user_id,
                    content=arguments["content"],
                    title=arguments.get("title", ""),
                    tags=arguments.get("tags", ""),
                )
                # Index the note for semantic search
                if self._embedder and self._embeddings_db and result.get("id"):
                    try:
                        text = f"{arguments.get('title', '')} {arguments['content']} {arguments.get('tags', '')}"
                        content_hash = Embedder.content_hash(text)
                        embedding = await self._embedder.embed(text)
                        await self._embeddings_db.store_embedding(
                            user_id, result["id"], content_hash, embedding
                        )
                    except Exception:
                        logger.warning("Failed to embed note %s", result["id"], exc_info=True)
                self._last_actions[user_id].append({"tool": "save_note", "result": result})
                return json.dumps({"status": "saved", "note": result})

            elif name == "search_notes":
                query = arguments["query"]
                # Keyword search
                keyword_results = await self._notes_db.search_notes(
                    user_id=user_id, query=query
                )
                # Semantic search (if available)
                semantic_results = []
                if self._embedder and self._embeddings_db:
                    try:
                        query_emb = await self._embedder.embed(query)
                        scored = await self._embeddings_db.search(user_id, query_emb, limit=10)
                        # Fetch the actual notes for top semantic matches
                        seen_ids = {n["id"] for n in keyword_results}
                        for match in scored:
                            if match["score"] >= 0.3 and match["note_id"] not in seen_ids:
                                note = await self._notes_db.get_note(user_id, match["note_id"])
                                if note:
                                    note["semantic_score"] = round(match["score"], 3)
                                    semantic_results.append(note)
                                    seen_ids.add(match["note_id"])
                    except Exception:
                        logger.warning("Semantic search failed", exc_info=True)
                # Merge: keyword results first, then semantic-only results
                all_results = keyword_results + semantic_results
                return json.dumps({"notes": all_results, "count": len(all_results)})

            elif name == "list_notes":
                results = await self._notes_db.list_notes(
                    user_id=user_id, limit=arguments.get("limit", 10)
                )
                return json.dumps({"notes": results, "count": len(results)})

            elif name == "delete_note":
                deleted = await self._notes_db.delete_note(
                    user_id=user_id, note_id=arguments["note_id"]
                )
                return json.dumps({"deleted": deleted})

            elif name == "web_search":
                max_results = min(arguments.get("max_results", 5), 10)
                results = await self._web.search(
                    query=arguments["query"], max_results=max_results
                )
                return json.dumps({"results": results, "count": len(results)})

            elif name == "fetch_url":
                result = await self._web.fetch_url(url=arguments["url"])
                return json.dumps(result)

            elif name == "recall_past_conversations":
                query = arguments["query"]
                # Search summaries by keyword
                results = await self._learning_db.search_summaries(
                    user_id=user_id, query=query, limit=5
                )
                if not results:
                    results = await self._learning_db.get_recent_summaries(user_id, limit=3)
                # Also search memory facts
                facts = await self._learning_db.search_facts(
                    user_id=user_id, query=query, limit=5
                )
                return json.dumps({
                    "summaries": results,
                    "facts": [f["fact"] for f in facts],
                    "count": len(results),
                })

            elif name == "save_user_preference":
                await self._learning_db.set_preference(
                    user_id=user_id, key=arguments["key"], value=arguments["value"]
                )
                self._last_actions[user_id].append({"tool": "save_user_preference", "result": arguments})
                return json.dumps({"status": "saved", "key": arguments["key"], "value": arguments["value"]})

            elif name == "create_reminder":
                if not self._reminders_db:
                    return json.dumps({"error": "Reminders not available"})
                result = await self._reminders_db.create_reminder(
                    user_id=user_id,
                    message=arguments["message"],
                    trigger_at=arguments["trigger_at"],
                    recurrence=arguments.get("recurrence", ""),
                )
                return json.dumps({"status": "created", "reminder": result})

            elif name == "list_reminders":
                if not self._reminders_db:
                    return json.dumps({"error": "Reminders not available"})
                results = await self._reminders_db.list_reminders(
                    user_id=user_id, limit=arguments.get("limit", 20)
                )
                return json.dumps({"reminders": results, "count": len(results)})

            elif name == "cancel_reminder":
                if not self._reminders_db:
                    return json.dumps({"error": "Reminders not available"})
                cancelled = await self._reminders_db.cancel_reminder(
                    user_id=user_id, reminder_id=arguments["reminder_id"]
                )
                return json.dumps({"cancelled": cancelled})

            elif name == "create_task":
                if not self._tasks_db:
                    return json.dumps({"error": "Tasks not available"})
                result = await self._tasks_db.create_task(
                    user_id=user_id,
                    title=arguments["title"],
                    description=arguments.get("description", ""),
                    priority=arguments.get("priority", "medium"),
                    due_date=arguments.get("due_date"),
                    tags=arguments.get("tags", ""),
                )
                self._last_actions[user_id].append({"tool": "create_task", "result": result})
                return json.dumps({"status": "created", "task": result})

            elif name == "list_tasks":
                if not self._tasks_db:
                    return json.dumps({"error": "Tasks not available"})
                results = await self._tasks_db.list_tasks(
                    user_id=user_id,
                    status=arguments.get("status"),
                    priority=arguments.get("priority"),
                    tag=arguments.get("tag"),
                    limit=arguments.get("limit", 20),
                )
                is_shopping = arguments.get("tag", "").lower() == "shopping"
                self._last_actions[user_id].append({
                    "tool": "list_tasks",
                    "result": results,
                    "shopping": is_shopping,
                })
                return json.dumps({"tasks": results, "count": len(results)})

            elif name == "update_task":
                if not self._tasks_db:
                    return json.dumps({"error": "Tasks not available"})
                result = await self._tasks_db.update_task(
                    user_id=user_id,
                    task_id=arguments["task_id"],
                    title=arguments.get("title"),
                    description=arguments.get("description"),
                    priority=arguments.get("priority"),
                    status=arguments.get("status"),
                    due_date=arguments.get("due_date"),
                    tags=arguments.get("tags"),
                )
                if result:
                    return json.dumps({"status": "updated", "task": result})
                return json.dumps({"error": "Task not found"})

            elif name == "complete_task":
                if not self._tasks_db:
                    return json.dumps({"error": "Tasks not available"})
                result = await self._tasks_db.complete_task(
                    user_id=user_id, task_id=arguments["task_id"]
                )
                if result:
                    return json.dumps({"status": "completed", "task": result})
                return json.dumps({"error": "Task not found"})

            elif name == "delete_task":
                if not self._tasks_db:
                    return json.dumps({"error": "Tasks not available"})
                deleted = await self._tasks_db.delete_task(
                    user_id=user_id, task_id=arguments["task_id"]
                )
                return json.dumps({"deleted": deleted})

            elif name == "get_due_today":
                if not self._tasks_db:
                    return json.dumps({"error": "Tasks not available"})
                results = await self._tasks_db.get_due_today(user_id=user_id)
                return json.dumps({"tasks": results, "count": len(results)})

            elif name == "get_uploaded_file":
                files = self._file_contexts.get(user_id, {})
                filename = arguments["filename"]
                # Try exact match first, then partial match
                text = files.get(filename)
                if text is None:
                    for stored_name, stored_text in files.items():
                        if filename.lower() in stored_name.lower():
                            text = stored_text
                            filename = stored_name
                            break
                if text is None:
                    return json.dumps({"error": f"File '{arguments['filename']}' not found. Use list_uploaded_files to see available files."})
                # Truncate very large documents for the tool response
                truncated = len(text) > 8000
                return json.dumps({
                    "filename": filename,
                    "content": text[:8000],
                    "truncated": truncated,
                    "total_chars": len(text),
                })

            elif name == "list_uploaded_files":
                files = self._file_contexts.get(user_id, {})
                file_list = [
                    {"filename": fname, "chars": len(text)}
                    for fname, text in files.items()
                ]
                return json.dumps({"files": file_list, "count": len(file_list)})

            elif name == "configure_digest":
                if not self._digest_db:
                    return json.dumps({"error": "Digest not available"})
                result = await self._digest_db.set_config(
                    user_id=user_id,
                    enabled=arguments.get("enabled"),
                    frequency=arguments.get("frequency"),
                    hour=arguments.get("hour"),
                    minute=arguments.get("minute"),
                )
                return json.dumps({"status": "configured", "config": result})

            elif name == "get_digest_config":
                if not self._digest_db:
                    return json.dumps({"error": "Digest not available"})
                cfg = await self._digest_db.get_config(user_id)
                if cfg:
                    return json.dumps({"config": cfg})
                return json.dumps({"config": None, "message": "No digest configured yet. Use configure_digest to set one up."})

            elif name == "export_data":
                fmt = arguments.get("format", "json")
                content, filename = await export_user_data(
                    user_id=user_id,
                    notes_db=self._notes_db,
                    tasks_db=self._tasks_db,
                    reminders_db=self._reminders_db,
                    learning_db=self._learning_db,
                    fmt=fmt,
                )
                # Store for the handler to pick up and send as a file
                if len(self._pending_exports) >= self._max_users:
                    self._pending_exports.popitem(last=False)
                self._pending_exports[user_id] = (content, filename)
                return json.dumps({"status": "ready", "filename": filename, "size_chars": len(content), "message": "Export file is ready and will be sent as a document."})

            else:
                return json.dumps({"error": f"Unknown tool: {name}"})
        except Exception as e:
            logger.exception("Tool execution error: %s", name)
            return json.dumps({"error": str(e)})

    async def _maybe_summarize_and_trim(self, user_id: int) -> None:
        """If conversation history is long enough, summarize it and persist before trimming."""
        history = self._get_history(user_id)
        if len(history) < SUMMARIZE_THRESHOLD:
            return

        # Extract user/assistant text messages for summarization
        conversation_text = []
        for msg in history:
            if msg["role"] in ("user", "assistant") and msg.get("content"):
                role_label = "User" if msg["role"] == "user" else "Assistant"
                conversation_text.append(f"{role_label}: {msg['content'][:200]}")

        if len(conversation_text) < 4:
            return

        # Use the LLM to generate a summary AND extract key facts
        summary_prompt = (
            "Analyze this conversation and produce:\n"
            "1. A 2-3 sentence summary of what was discussed\n"
            "2. Comma-separated topic keywords\n"
            "3. Key facts about the user extracted from this conversation "
            "(things they mentioned about themselves, their preferences, decisions, "
            "goals, people they mentioned, important dates, etc.)\n\n"
            + "\n".join(conversation_text[-12:])
            + '\n\nRespond in JSON:\n'
            '{"summary": "...", "topics": "keyword1,keyword2,...", '
            '"facts": [{"fact": "...", "category": "preference|personal|goal|decision|contact|general"}, ...]}'
        )
        facts: list[dict] = []
        try:
            response = await litellm.acompletion(
                model=self._model,
                messages=[{"role": "user", "content": summary_prompt}],
                api_base=self._api_base,
                api_key=self._api_key or None,
                timeout=30,
            )
            raw = response.choices[0].message.content or "{}"
            # Try to parse JSON from the response
            raw = raw.strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            data = json.loads(raw)
            summary = data.get("summary", raw[:500])
            topics = data.get("topics", "")
            facts = data.get("facts", [])
        except Exception:
            logger.warning("Failed to generate conversation summary for user %s", user_id)
            # Fallback: simple concatenation of recent messages
            summary = "; ".join(
                msg.get("content", "")[:100]
                for msg in history[-6:]
                if msg["role"] in ("user", "assistant") and msg.get("content")
            )
            topics = ""

        result = await self._learning_db.save_summary(
            user_id=user_id,
            summary=summary,
            topics=topics,
            message_count=len(history),
        )
        logger.info("Saved conversation summary for user %s (%d messages)", user_id, len(history))

        # Save extracted facts (with dedup — duplicates boost existing relevance)
        if facts:
            summary_id = result.get("id")
            count = await self._learning_db.save_facts(user_id, facts, summary_id)
            logger.info("Extracted %d new facts from conversation for user %s", count, user_id)

        # Apply decay to older facts
        await self._learning_db.decay_facts(user_id)

    async def _maybe_update_persona(self, user_id: int) -> None:
        """Periodically synthesize feedback and preferences into an evolved persona prompt."""
        stats = await self._learning_db.get_feedback_stats(user_id)
        prefs = await self._learning_db.get_all_preferences(user_id)

        # Only update persona after enough signal (at least 3 feedback entries or 3 preferences)
        if (stats.get("total") or 0) < 3 and len(prefs) < 3:
            return

        existing = await self._learning_db.get_persona(user_id)
        feedback_entries = await self._learning_db.get_recent_feedback(user_id, limit=10)

        synthesis_prompt = (
            "Based on this user data, write a short (3-5 sentence) personality adaptation prompt "
            "that customizes how an AI assistant should interact with this specific user. "
            "Focus on tone, style, level of detail, and topics of interest.\n\n"
        )
        if prefs:
            synthesis_prompt += "User preferences:\n" + "\n".join(f"- {k}: {v}" for k, v in prefs.items()) + "\n\n"
        if feedback_entries:
            feedback_lines = []
            for f in feedback_entries[:5]:
                rating_label = "positive" if f["rating"] >= 4 else ("negative" if f["rating"] <= 2 else "neutral")
                line = f"- {rating_label} feedback"
                if f.get("comment"):
                    line += f": {f['comment']}"
                feedback_lines.append(line)
            synthesis_prompt += "Recent feedback:\n" + "\n".join(feedback_lines) + "\n\n"
        if existing and existing.get("persona_prompt"):
            synthesis_prompt += f"Current persona (refine this):\n{existing['persona_prompt']}\n\n"

        synthesis_prompt += "Respond with ONLY the persona prompt text, no explanation."

        try:
            response = await litellm.acompletion(
                model=self._model,
                messages=[{"role": "user", "content": synthesis_prompt}],
                api_base=self._api_base,
                api_key=self._api_key or None,
                timeout=30,
            )
            persona_prompt = (response.choices[0].message.content or "").strip()
            if persona_prompt:
                traits = {
                    "feedback_count": stats.get("total", 0),
                    "avg_rating": round(stats.get("avg_rating") or 0, 2),
                    "preference_count": len(prefs),
                }
                await self._learning_db.save_persona(user_id, persona_prompt, traits)
                logger.info("Updated persona for user %s", user_id)
        except Exception:
            logger.warning("Failed to update persona for user %s", user_id)

    async def chat_with_image(self, user_id: int, image_data: bytes, caption: str, mime_type: str = "image/jpeg") -> str:
        """Send an image to the vision model along with an optional caption and return the reply."""
        b64 = base64.b64encode(image_data).decode("ascii")
        data_url = f"data:{mime_type};base64,{b64}"

        user_text = caption or "What is in this image? Describe it in detail."
        content: list[dict[str, Any]] = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]

        history = self._get_history(user_id)
        # Store a text-only version in history for context continuity
        history.append({"role": "user", "content": f"[Sent an image] {user_text}"})

        await self._maybe_summarize_and_trim(user_id)
        if len(history) > MAX_HISTORY_MESSAGES:
            history[:] = history[-MAX_HISTORY_MESSAGES:]

        system_prompt = await self._build_system_prompt(user_id)
        # Build messages with the multimodal content only for the latest message
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *history[:-1],
            {"role": "user", "content": content},
        ]

        try:
            response = await litellm.acompletion(
                model=self._model,
                messages=messages,
                api_base=self._api_base,
                api_key=self._api_key or None,
                timeout=90,
            )
            text = response.choices[0].message.content or ""
            history.append({"role": "assistant", "content": text})
            return text
        except Exception:
            logger.exception("Vision API error for user %s", user_id)
            history.pop()
            return "Sorry, I couldn't analyze that image. The vision model may not be available. Please try again later."

    async def chat(self, user_id: int, user_message: str) -> str:
        """Send a user message and return the assistant's reply, handling tool calls."""
        self._last_actions.pop(user_id, None)
        history = self._get_history(user_id)
        history.append({"role": "user", "content": user_message})

        # Summarize before trimming so we don't lose context
        await self._maybe_summarize_and_trim(user_id)

        if len(history) > MAX_HISTORY_MESSAGES:
            history[:] = history[-MAX_HISTORY_MESSAGES:]

        system_prompt = await self._build_system_prompt(user_id)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *history,
        ]

        history_snapshot_len = len(history)
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                response = await litellm.acompletion(
                    model=self._model,
                    messages=messages,
                    api_base=self._api_base,
                    api_key=self._api_key or None,
                    tools=TOOLS,
                    timeout=60,
                )
                choice = response.choices[0]
                assistant_msg = choice.message

                if not assistant_msg.tool_calls:
                    text = assistant_msg.content or ""
                    history.append({"role": "assistant", "content": text})
                    return text

                # Process tool calls
                tool_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": assistant_msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in assistant_msg.tool_calls
                    ],
                }
                messages.append(tool_msg)
                history.append(tool_msg)

                for tc in assistant_msg.tool_calls:
                    args = json.loads(tc.function.arguments)
                    result = await self._execute_tool(user_id, tc.function.name, args)
                    tool_result = {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": result,
                    }
                    messages.append(tool_result)
                    history.append(tool_result)

            # Fallback if tool loop exhausted
            return "I processed your request but couldn't finalize a response. Please try again."

        except litellm.exceptions.RateLimitError:
            logger.warning("Rate limited by LiteLLM API for user %s", user_id)
            del history[history_snapshot_len:]
            return "I'm being rate limited right now. Please try again in a moment."

        except litellm.exceptions.Timeout:
            logger.warning("LiteLLM API timeout for user %s", user_id)
            del history[history_snapshot_len:]
            return "The AI service is taking too long to respond. Please try again."

        except Exception:
            logger.exception("LiteLLM API error for user %s", user_id)
            del history[history_snapshot_len:]
            return "Something went wrong while generating a response. Please try again later."

    async def record_feedback(
        self, user_id: int, rating: int, comment: str = ""
    ) -> dict:
        """Record user feedback on the last assistant response."""
        history = self._histories.get(user_id, [])
        last_user_msg = ""
        last_assistant_msg = ""
        for msg in reversed(history):
            if msg["role"] == "assistant" and not last_assistant_msg and msg.get("content"):
                last_assistant_msg = msg["content"][:500]
            if msg["role"] == "user" and not last_user_msg and msg.get("content"):
                last_user_msg = msg["content"][:500]
            if last_user_msg and last_assistant_msg:
                break

        result = await self._learning_db.save_feedback(
            user_id=user_id,
            rating=rating,
            comment=comment,
            message_text=last_user_msg,
            assistant_response=last_assistant_msg,
        )

        # Trigger persona update after feedback
        await self._maybe_update_persona(user_id)
        return result

    def clear_history(self, user_id: int) -> None:
        """Clear conversation history for a user."""
        self._histories.pop(user_id, None)
