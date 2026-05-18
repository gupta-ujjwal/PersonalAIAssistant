# Telegram AI Assistant

A personal AI assistant that lives in Telegram. It uses LiteLLM (via a compatible API gateway) to power conversations, and stores your notes, tasks, reminders, and preferences in local SQLite databases.

## Features

- **AI Chat** — natural-language conversations powered by LiteLLM (GPT-4 or any compatible model)
- **Voice & Audio Transcription** — send voice messages or audio files and they're automatically transcribed via Whisper, then answered by the AI
- **Image Analysis** — send photos or images for AI vision analysis (requires a vision-capable model like GPT-4o)
- **Document Processing** — upload PDF, DOCX, TXT, MD, or CSV files for extraction and AI-powered summarization
- **Notes & Ideas** — save, search, list, and delete notes through natural language ("remember this idea…", "what were my notes about X?")
- **Tasks / Todos** — create, list, complete, and delete tasks with priorities, due dates, and tags
- **Reminders** — set one-time or recurring reminders using natural language ("remind me to call John at 3pm every day")
- **Web Search & URL Fetching** — search the web via DuckDuckGo or summarize a specific URL
- **Daily Digest** — opt-in scheduled digest summarizing your tasks, reminders, and recent activity
- **Learning & Preferences** — the assistant learns your communication style over time (tone, verbosity, formatting) and adapts
- **Data Export** — export all your data (notes, tasks, reminders, preferences) as JSON or Markdown
- **Persistent Storage** — all data is stored in SQLite databases under a configurable data directory
- **Voice via Alexa** — talk to the same assistant hands-free through an Amazon Echo (optional custom skill, see [docs/alexa-setup.md](docs/alexa-setup.md))

## Project Structure

```
├── main.py                  # Entry point
├── pyproject.toml           # Project metadata and dependencies
├── .env.example             # Example environment variables
└── src/
    ├── config.py            # Configuration from environment variables
    ├── export.py            # Data export (JSON / Markdown)
    ├── bot/
    │   ├── bot.py           # Bot initialization, dispatcher setup
    │   └── handlers.py      # Telegram command and message handlers
    ├── ai/
    │   ├── client.py        # LiteLLM AI client with tool-calling support
    │   ├── transcriber.py   # Whisper audio transcription
    │   └── documents.py     # PDF/DOCX/TXT text extraction
    ├── storage/
    │   ├── database.py      # Notes database (SQLite)
    │   ├── tasks.py         # Tasks database
    │   ├── reminders.py     # Reminders database
    │   ├── learning.py      # User preferences & conversation summaries
    │   └── digest.py        # Digest configuration storage
    ├── scheduler/
    │   └── runner.py        # Background scheduler for reminders & digests
    └── web/
        └── fetcher.py       # Web search (DuckDuckGo) & URL content extraction
```

## Prerequisites

- Python 3.11+
- A Telegram bot token (from [@BotFather](https://t.me/BotFather))
- Access to a LiteLLM-compatible API endpoint

## Setup

1. **Clone the repository** and enter the project directory.

2. **Create a virtual environment and install dependencies:**

   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```

3. **Configure environment variables.** Copy the example file and fill in your values:

   ```bash
   cp .env.example .env
   ```

   Then edit `.env` with your actual credentials (see below).

## Environment Variables

| Variable             | Required | Default                        | Description                                                                 |
|----------------------|----------|--------------------------------|-----------------------------------------------------------------------------|
| `TELEGRAM_BOT_TOKEN` | Yes      | —                              | Bot token from Telegram's @BotFather                                        |
| `LITELLM_API_BASE`   | No       | `https://grid.ai.juspay.net`   | Base URL of the LiteLLM-compatible API                                      |
| `LITELLM_API_KEY`    | No       | (empty)                        | API key for the LiteLLM endpoint                                            |
| `LITELLM_MODEL`      | No       | `gpt-4`                        | Model name to use for chat completions                                      |
| `WHISPER_MODEL`      | No       | `whisper-1`                    | Model name for audio transcription                                          |
| `LOG_LEVEL`          | No       | `INFO`                         | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`)                         |
| `DATA_DIR`           | No       | `data`                         | Directory for SQLite databases and persistent storage                       |
| `ALEXA_USER_MAP`     | No       | (empty)                        | `alexaUserId:telegramUserId` pairs; enables the `/alexa` endpoint when set   |
| `ALEXA_SKILL_ID`     | No       | (empty)                        | Alexa skill ID; when set, requests for other skills are rejected             |
| `ALEXA_RESPONSE_DEADLINE` | No  | `7.0`                          | Seconds to wait before deferring a slow voice reply to Telegram              |

## How to Run

```bash
# Activate the virtual environment
source .venv/bin/activate

# Start the bot
python main.py
```

The bot starts in long-polling mode and logs to stdout.

## Bot Commands

| Command                     | Description                              |
|-----------------------------|------------------------------------------|
| `/start`                    | Start the bot and see a welcome message  |
| `/help`                     | List all available commands              |
| `/clear`                    | Clear conversation history               |
| `/notes`                    | List your saved notes                    |
| `/deletenote <id>`          | Delete a note by ID                      |
| `/tasks`                    | List your tasks                          |
| `/donetask <id>`            | Mark a task as done                      |
| `/deletetask <id>`          | Delete a task                            |
| `/reminders`                | List active reminders                    |
| `/cancelreminder <id>`      | Cancel a reminder                        |
| `/feedback <1-5> [comment]` | Rate the last AI response                |
| `/preferences`              | View your saved preferences              |
| `/digest`                   | View or toggle daily digest settings     |
| `/export [json\|markdown]`  | Export all your data as a file           |

## Voice Setup (Alexa)

The assistant can also be driven hands-free from an Amazon Echo. You speak to
Alexa, Amazon forwards the request to a `/alexa` route on the assistant's web
server, and the **same agent** that powers Telegram answers — voice and text
share one conversation history and one set of notes, tasks, and reminders.

The `/alexa` endpoint is **disabled by default**. It is registered only when
`ALEXA_USER_MAP` is set, so the feature is fully opt-in.

High-level steps (see [docs/alexa-setup.md](docs/alexa-setup.md) for the full
walkthrough):

1. **Expose the server over HTTPS** — the server binds `127.0.0.1` and speaks
   plain HTTP, so put a tunnel in front: ngrok with a static domain, a
   Cloudflare Tunnel, or your own domain behind a reverse proxy.
2. **Create a custom skill** in the [Alexa Developer Console](https://developer.amazon.com/alexa/console/ask)
   and import [`alexa/interaction-model.json`](alexa/interaction-model.json).
3. **Set the skill's endpoint** to your HTTPS URL (`https://<host>/alexa`).
4. **Map users** — put `alexaUserId:telegramUserId` pairs in `ALEXA_USER_MAP`,
   set `ALEXA_SKILL_ID`, and restart.

Then: *"Alexa, ask Zarvis to add milk to my shopping list."*

## Development

Install dev dependencies:

```bash
pip install -e ".[dev]"
```

Run linting and tests:

```bash
ruff check .
pytest
```
