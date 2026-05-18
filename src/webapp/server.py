import hashlib
import hmac
import json
import logging
import os
import time
from urllib.parse import parse_qs, unquote

from aiohttp import web
from aiohttp.web import middleware

from src.storage.database import NotesDB
from src.storage.reminders import RemindersDB
from src.storage.tasks import TasksDB

MAX_INIT_DATA_AGE_SECONDS = 300  # 5 minutes

logger = logging.getLogger(__name__)


def validate_init_data(init_data: str, bot_token: str) -> dict | None:
    """Validate Telegram WebApp initData and return parsed user info.

    Returns the user dict if valid, None otherwise.
    """
    parsed = parse_qs(init_data)

    # Extract the hash
    received_hash = parsed.get("hash", [None])[0]
    if not received_hash:
        return None

    # Build the data-check-string: alphabetically sorted key=value pairs, excluding hash
    items = []
    for key, values in parsed.items():
        if key == "hash":
            continue
        items.append((key, values[0]))
    items.sort(key=lambda x: x[0])
    data_check_string = "\n".join(f"{k}={v}" for k, v in items)

    # Compute HMAC-SHA256
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash):
        return None

    # Check auth_date is within allowed window
    auth_date_str = parsed.get("auth_date", [None])[0]
    if auth_date_str:
        try:
            auth_date = int(auth_date_str)
            if abs(time.time() - auth_date) > MAX_INIT_DATA_AGE_SECONDS:
                return None
        except (ValueError, TypeError):
            return None

    # Parse user JSON
    user_raw = parsed.get("user", [None])[0]
    if not user_raw:
        return None

    try:
        return json.loads(unquote(user_raw))
    except (json.JSONDecodeError, TypeError):
        return None


def get_user_id_from_request(request: web.Request) -> int | None:
    """Extract and validate user_id from the Authorization header (initData)."""
    auth = request.headers.get("Authorization", "")
    if not auth:
        return None

    bot_token = request.app["bot_token"]
    user = validate_init_data(auth, bot_token)
    if user and "id" in user:
        return user["id"]
    return None


async def handle_notes_list(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    notes_db: NotesDB = request.app["notes_db"]
    q = request.query.get("q", "").strip()

    if q:
        notes = await notes_db.search_notes(user_id, q, limit=50)
    else:
        notes = await notes_db.list_notes(user_id, limit=50)

    return web.json_response({"notes": notes})


async def handle_tasks_list(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    tasks_db: TasksDB = request.app["tasks_db"]
    status = request.query.get("status")
    priority = request.query.get("priority")
    q = request.query.get("q", "").strip()

    if q:
        tasks = await tasks_db.search_tasks(user_id, q, status=status, limit=50)
    else:
        tasks = await tasks_db.list_tasks(user_id, status=status, priority=priority, limit=50)
    return web.json_response({"tasks": tasks})


async def handle_task_toggle(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        task_id = int(request.match_info["task_id"])
    except ValueError:
        return web.json_response({"error": "invalid task_id"}, status=400)
    tasks_db: TasksDB = request.app["tasks_db"]

    task = await tasks_db.get_task(user_id, task_id)
    if not task:
        return web.json_response({"error": "not found"}, status=404)

    # done -> todo, in_progress -> done, todo -> done
    new_status = "todo" if task["status"] == "done" else "done"
    updated = await tasks_db.update_task(user_id, task_id, status=new_status)
    return web.json_response({"task": updated})


async def handle_dashboard_stats(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    tasks_db: TasksDB = request.app["tasks_db"]

    all_tasks = await tasks_db.list_tasks(user_id, limit=200)
    due_today = await tasks_db.get_due_today(user_id)

    tasks_by_status = {"todo": 0, "in_progress": 0, "done": 0}
    tasks_by_priority = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for t in all_tasks:
        tasks_by_status[t["status"]] = tasks_by_status.get(t["status"], 0) + 1
        tasks_by_priority[t["priority"]] = tasks_by_priority.get(t["priority"], 0) + 1

    return web.json_response(
        {
            "tasks_total": len(all_tasks),
            "tasks_by_status": tasks_by_status,
            "tasks_by_priority": tasks_by_priority,
            "due_today_count": len(due_today),
            "due_today": due_today,
        }
    )


async def handle_reminders_list(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    reminders_db: RemindersDB = request.app["reminders_db"]
    reminders = await reminders_db.list_reminders(user_id, limit=50)
    return web.json_response({"reminders": reminders})


async def handle_reminders_create(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        body = await request.json()
    except (ValueError, TypeError):
        return web.json_response({"error": "invalid JSON"}, status=400)

    message = body.get("message", "").strip()
    trigger_at = body.get("trigger_at", "").strip()
    recurrence = body.get("recurrence", "").strip()

    if not message:
        return web.json_response({"error": "message is required"}, status=400)
    if not trigger_at:
        return web.json_response({"error": "trigger_at is required"}, status=400)

    reminders_db: RemindersDB = request.app["reminders_db"]
    reminder = await reminders_db.create_reminder(user_id, message, trigger_at, recurrence)
    return web.json_response({"reminder": reminder}, status=201)


async def handle_reminders_update(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        reminder_id = int(request.match_info["reminder_id"])
    except ValueError:
        return web.json_response({"error": "invalid reminder_id"}, status=400)

    try:
        body = await request.json()
    except (ValueError, TypeError):
        return web.json_response({"error": "invalid JSON"}, status=400)

    reminders_db: RemindersDB = request.app["reminders_db"]
    reminder = await reminders_db.update_reminder(
        user_id,
        reminder_id,
        message=body.get("message"),
        trigger_at=body.get("trigger_at"),
        recurrence=body.get("recurrence"),
    )
    if not reminder:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response({"reminder": reminder})


async def handle_settings_get(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    learning_db = request.app["learning_db"]
    prefs = await learning_db.get_all_preferences(user_id)
    return web.json_response({"settings": prefs})


async def handle_settings_patch(request: web.Request) -> web.Response:
    user_id = get_user_id_from_request(request)
    if user_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        body = await request.json()
    except (ValueError, TypeError):
        return web.json_response({"error": "invalid JSON"}, status=400)

    learning_db = request.app["learning_db"]
    for key, value in body.items():
        if isinstance(value, str):
            await learning_db.set_preference(user_id, key, value)

    prefs = await learning_db.get_all_preferences(user_id)
    return web.json_response({"settings": prefs})


async def handle_index(request: web.Request) -> web.Response:
    static_dir = os.path.join(os.path.dirname(__file__), "static")
    index_path = os.path.join(static_dir, "index.html")
    return web.FileResponse(index_path)


@middleware
async def cors_middleware(request: web.Request, handler):
    """CORS middleware — restrict to same-origin and Telegram WebApp origins."""
    origin = request.headers.get("Origin", "")
    allowed_origins = request.app.get("allowed_origins", set())

    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        resp = await handler(request)

    if origin in allowed_origins:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Max-Age"] = "3600"

    return resp


def create_webapp(
    bot_token: str,
    notes_db: NotesDB,
    tasks_db: TasksDB,
    reminders_db: RemindersDB | None = None,
    learning_db=None,
    allowed_origins: set[str] | None = None,
    ai_client=None,
    bot=None,
    alexa_user_map: dict[str, int] | None = None,
    alexa_skill_id: str = "",
    alexa_deadline: float = 7.0,
) -> web.Application:
    app = web.Application(middlewares=[cors_middleware])
    app["bot_token"] = bot_token
    app["notes_db"] = notes_db
    app["tasks_db"] = tasks_db
    app["reminders_db"] = reminders_db
    app["learning_db"] = learning_db
    app["allowed_origins"] = allowed_origins or set()

    # API routes
    app.router.add_get("/api/notes", handle_notes_list)
    app.router.add_get("/api/tasks", handle_tasks_list)
    app.router.add_post("/api/tasks/{task_id}/toggle", handle_task_toggle)
    app.router.add_get("/api/dashboard/stats", handle_dashboard_stats)
    app.router.add_get("/api/reminders", handle_reminders_list)
    app.router.add_post("/api/reminders", handle_reminders_create)
    app.router.add_patch("/api/reminders/{reminder_id}", handle_reminders_update)
    app.router.add_get("/api/settings", handle_settings_get)
    app.router.add_patch("/api/settings", handle_settings_patch)

    # Alexa skill endpoint — registered only when at least one user is mapped,
    # so unsetting ALEXA_USER_MAP fully disables the feature (rollback path).
    if alexa_user_map:
        from src.webapp.alexa import handle_alexa_request

        app["ai_client"] = ai_client
        app["bot"] = bot
        app["alexa_user_map"] = alexa_user_map
        app["alexa_skill_id"] = alexa_skill_id
        app["alexa_deadline"] = alexa_deadline
        app.router.add_post("/alexa", handle_alexa_request)

    # Frontend
    app.router.add_get("/", handle_index)
    static_dir = os.path.join(os.path.dirname(__file__), "static")
    app.router.add_static("/static", static_dir)

    return app


async def start_webapp(
    bot_token: str,
    notes_db: NotesDB,
    tasks_db: TasksDB,
    port: int,
    reminders_db: RemindersDB | None = None,
    learning_db=None,
    allowed_origins: set[str] | None = None,
    ai_client=None,
    bot=None,
    alexa_user_map: dict[str, int] | None = None,
    alexa_skill_id: str = "",
    alexa_deadline: float = 7.0,
) -> web.AppRunner:
    app = create_webapp(
        bot_token,
        notes_db,
        tasks_db,
        reminders_db=reminders_db,
        learning_db=learning_db,
        allowed_origins=allowed_origins,
        ai_client=ai_client,
        bot=bot,
        alexa_user_map=alexa_user_map,
        alexa_skill_id=alexa_skill_id,
        alexa_deadline=alexa_deadline,
    )
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    logger.info("Mini App web server started on port %d", port)
    return runner
