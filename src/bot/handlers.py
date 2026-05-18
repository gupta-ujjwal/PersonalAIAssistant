import html
import logging

from aiogram import Bot, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, ErrorEvent, Message

from src.ai import AIClient
from src.ai.documents import extract_text_from_file
from src.ai.transcriber import Transcriber, TranscriptionError
from src.bot.formatting import md_to_telegram_html
from src.bot.keyboards import (
    after_list_reply_keyboard,
    after_save_keyboard,
    main_reply_keyboard,
    profile_update_keyboard,
    shopping_list_keyboard,
    task_list_keyboard,
)
from src.export import export_user_data
from src.storage import NotesDB
from src.storage.digest import DigestDB
from src.storage.learning import LearningDB
from src.storage.reminders import RemindersDB
from src.storage.tasks import TasksDB

logger = logging.getLogger(__name__)

router = Router()


@router.message(CommandStart())
async def handle_start(message: Message) -> None:
    await message.answer(
        "Hey, I'm Zarvis. Send me anything \u2014 text, voice, photos, files \u2014 and I'll handle it.\n\n"
        "I keep your notes, tasks, shopping lists, and reminders. "
        "Just talk to me like a normal person. /help if you want the full list.",
        reply_markup=main_reply_keyboard(),
    )


@router.message(Command("help"))
async def handle_help(message: Message) -> None:
    await message.answer(
        "<b>Commands</b>\n\n"
        "/tasks \u2014 your tasks &amp; shopping list\n"
        "/notes \u2014 saved notes\n"
        "/reminders \u2014 active reminders\n"
        "/preferences \u2014 your saved prefs\n"
        "/digest \u2014 daily digest settings\n"
        "/export \u2014 download all your data\n"
        "/clear \u2014 reset conversation\n\n"
        "Or just talk to me. I handle text, voice, images, and docs (PDF/DOCX/TXT). "
        "Tap the buttons under messages for quick actions."
    )


@router.message(Command("clear"))
async def handle_clear(message: Message, ai_client: AIClient) -> None:
    user_id = message.from_user.id if message.from_user else 0
    ai_client.clear_history(user_id)
    await message.answer("History cleared.")


@router.message(Command("notes"))
async def handle_notes(message: Message, notes_db: NotesDB) -> None:
    user_id = message.from_user.id if message.from_user else 0
    notes = await notes_db.list_notes(user_id, limit=10)
    if not notes:
        await message.answer("No notes yet.")
        return

    lines = ["<b>Your recent notes:</b>\n"]
    for note in notes:
        title = html.escape(note["title"] or "(untitled)")
        tags = f" <code>{html.escape(note['tags'])}</code>" if note["tags"] else ""
        lines.append(f"<b>#{note['id']}</b> {title}{tags}\n{html.escape(note['content'][:100])}")
        lines.append("\u2500" * 20)
    await message.answer("\n".join(lines), reply_markup=after_list_reply_keyboard())


@router.message(Command("deletenote"))
async def handle_delete_note(message: Message, notes_db: NotesDB) -> None:
    user_id = message.from_user.id if message.from_user else 0
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip().isdigit():
        await message.answer("Usage: /deletenote &lt;id&gt;\nExample: /deletenote 3")
        return

    note_id = int(args[1].strip())
    deleted = await notes_db.delete_note(user_id, note_id)
    if deleted:
        await message.answer(f"Note #{note_id} deleted.")
    else:
        await message.answer(f"Note #{note_id} not found or already deleted.")


@router.message(Command("feedback"))
async def handle_feedback(message: Message, ai_client: AIClient) -> None:
    """Handle /feedback <1-5> [optional comment] — rate the last assistant response."""
    user_id = message.from_user.id if message.from_user else 0
    args = (message.text or "").split(maxsplit=2)

    if len(args) < 2:
        await message.answer(
            "Usage: /feedback &lt;1-5&gt; [comment]\n"
            "Example: /feedback 5 Great answer!\n"
            "Example: /feedback 2 Too verbose, be more concise"
        )
        return

    try:
        rating = int(args[1])
        if not 1 <= rating <= 5:
            raise ValueError
    except ValueError:
        await message.answer("Rating must be a number from 1 to 5.")
        return

    comment = args[2].strip() if len(args) > 2 else ""
    result = await ai_client.record_feedback(user_id, rating, comment)

    ack = "Noted, I'll adjust." if rating <= 2 else "Got it, thanks."
    await message.answer(f"{ack} ({rating}/5)")


@router.message(Command("preferences"))
async def handle_preferences(message: Message, ai_client: AIClient) -> None:
    """Show the user's saved preferences."""
    user_id = message.from_user.id if message.from_user else 0
    prefs = await ai_client._learning_db.get_all_preferences(user_id)
    if not prefs:
        await message.answer("No preferences saved yet. Tell me how you like things and I'll remember.")
        return

    # Card-style profile display
    sep = "\u2500" * 25
    lines = [
        f"<b>\U0001f464 Your Profile</b>\n{sep}",
    ]
    for key, value in prefs.items():
        lines.append(f"  <b>{html.escape(key)}:</b> <code>{html.escape(value)}</code>")
    lines.append(sep)
    await message.answer("\n".join(lines), reply_markup=profile_update_keyboard())


@router.message(Command("reminders"))
async def handle_reminders(message: Message, reminders_db: RemindersDB) -> None:
    """List the user's active reminders."""
    user_id = message.from_user.id if message.from_user else 0
    reminders = await reminders_db.list_reminders(user_id, limit=20)
    if not reminders:
        await message.answer("No active reminders.")
        return

    lines = ["<b>Reminders</b>\n"]
    for r in reminders:
        recur = f"  \u2014 <code>{html.escape(r['recurrence'])}</code>" if r["recurrence"] else ""
        lines.append(f"\u23f0 <b>#{r['id']}</b> {html.escape(r['message'])}\n   <code>{html.escape(r['trigger_at'][:16])}</code>{recur}")
    await message.answer("\n".join(lines))


@router.message(Command("cancelreminder"))
async def handle_cancel_reminder(message: Message, reminders_db: RemindersDB) -> None:
    """Cancel a reminder by ID."""
    user_id = message.from_user.id if message.from_user else 0
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip().isdigit():
        await message.answer("Usage: /cancelreminder &lt;id&gt;\nExample: /cancelreminder 3")
        return

    reminder_id = int(args[1].strip())
    cancelled = await reminders_db.cancel_reminder(user_id, reminder_id)
    if cancelled:
        await message.answer(f"Reminder #{reminder_id} cancelled.")
    else:
        await message.answer(f"Reminder #{reminder_id} not found or already cancelled.")


@router.message(Command("tasks"))
async def handle_tasks(message: Message, tasks_db: TasksDB) -> None:
    """List the user's tasks/todos."""
    user_id = message.from_user.id if message.from_user else 0
    tasks = await tasks_db.list_tasks(user_id, limit=20)
    if not tasks:
        await message.answer(
            "No tasks yet. Just tell me what you need to do.",
            reply_markup=main_reply_keyboard(),
        )
        return

    # Split shopping items from regular tasks
    shopping = [t for t in tasks if "shopping" in (t.get("tags") or "").lower() and t["status"] != "done"]
    regular = [t for t in tasks if t not in shopping]

    lines = ["<b>Tasks</b>\n"]
    for t in regular:
        status_icon = {"todo": "\u2b1c", "in_progress": "\u25b6\ufe0f", "done": "\u2705"}.get(t["status"], "\u2b1c")
        priority_label = ""
        if t["priority"] == "critical":
            priority_label = " \u203c\ufe0f"
        elif t["priority"] == "high":
            priority_label = " \u2757"
        due = f"  \u2014 <code>{html.escape(t['due_date'][:10])}</code>" if t["due_date"] else ""
        lines.append(f"{status_icon} <b>#{t['id']}</b> {html.escape(t['title'])}{priority_label}{due}")

    keyboard = task_list_keyboard(regular) if regular else None
    await message.answer("\n".join(lines), reply_markup=keyboard)

    if shopping:
        shop_lines = ["<b>\U0001f6d2 Shopping list</b>\n"]
        for s in shopping:
            shop_lines.append(f"\u2610 {html.escape(s['title'])}")
        await message.answer("\n".join(shop_lines), reply_markup=shopping_list_keyboard(shopping))


@router.message(Command("donetask"))
async def handle_done_task(message: Message, tasks_db: TasksDB) -> None:
    """Mark a task as done."""
    user_id = message.from_user.id if message.from_user else 0
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip().isdigit():
        await message.answer("Usage: /donetask &lt;id&gt;\nExample: /donetask 3")
        return

    task_id = int(args[1].strip())
    result = await tasks_db.complete_task(user_id, task_id)
    if result:
        await message.answer(f"Task #{task_id} marked as done!")
    else:
        await message.answer(f"Task #{task_id} not found.")


@router.message(Command("deletetask"))
async def handle_delete_task(message: Message, tasks_db: TasksDB) -> None:
    """Delete a task."""
    user_id = message.from_user.id if message.from_user else 0
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip().isdigit():
        await message.answer("Usage: /deletetask &lt;id&gt;\nExample: /deletetask 3")
        return

    task_id = int(args[1].strip())
    deleted = await tasks_db.delete_task(user_id, task_id)
    if deleted:
        await message.answer(f"Task #{task_id} deleted.")
    else:
        await message.answer(f"Task #{task_id} not found or already deleted.")


@router.message(Command("digest"))
async def handle_digest(message: Message, ai_client: AIClient, digest_db: DigestDB) -> None:
    """Show or toggle digest configuration."""
    user_id = message.from_user.id if message.from_user else 0
    args = (message.text or "").split(maxsplit=1)

    if len(args) >= 2:
        sub = args[1].strip().lower()
        if sub == "off":
            await digest_db.set_config(user_id, enabled=False)
            await message.answer("Digest disabled. Use /digest on to re-enable.")
            return
        elif sub == "on":
            await digest_db.set_config(user_id, enabled=True)
            cfg = await digest_db.get_config(user_id)
            await message.answer(
                f"Digest enabled! You'll receive a {cfg['frequency']} digest at "
                f"{cfg['hour']:02d}:{cfg['minute']:02d} UTC."
            )
            return

    cfg = await digest_db.get_config(user_id)
    if cfg:
        status = "\u2705 on" if cfg["enabled"] else "\u274c off"
        await message.answer(
            f"<b>Digest</b>\n\n"
            f"Status: {status}\n"
            f"Frequency: <code>{cfg['frequency']}</code>\n"
            f"Time: <code>{cfg['hour']:02d}:{cfg['minute']:02d} UTC</code>\n"
            f"Last sent: <code>{cfg.get('last_sent_at') or 'never'}</code>\n\n"
            f"/digest on | /digest off"
        )
    else:
        await message.answer("No digest configured. Use /digest on or tell me when you want it.")


@router.message(Command("export"))
async def handle_export(
    message: Message, notes_db: NotesDB, tasks_db: TasksDB,
    reminders_db: RemindersDB, learning_db: LearningDB,
) -> None:
    """Export user data as a file."""
    user_id = message.from_user.id if message.from_user else 0
    args = (message.text or "").split(maxsplit=1)
    fmt = "json"
    if len(args) >= 2 and args[1].strip().lower() in ("markdown", "md"):
        fmt = "markdown"

    await message.answer(f"Preparing your {fmt} export...")
    content, filename = await export_user_data(
        user_id=user_id,
        notes_db=notes_db,
        tasks_db=tasks_db,
        reminders_db=reminders_db,
        learning_db=learning_db,
        fmt=fmt,
    )
    doc = BufferedInputFile(content.encode("utf-8"), filename=filename)
    await message.answer_document(doc, caption=f"Here's your data export ({fmt}).")


def _pick_keyboard(actions: list[dict]) -> "InlineKeyboardMarkup | None":
    """Choose an inline keyboard based on the tool actions from the last AI chat round."""
    from aiogram.types import InlineKeyboardMarkup

    if not actions:
        return None

    for action in reversed(actions):
        tool = action.get("tool")

        if tool == "list_tasks":
            tasks = action.get("result", [])
            active = [t for t in tasks if t.get("status") != "done"]
            if not active:
                return None
            if action.get("shopping"):
                return shopping_list_keyboard(active)
            return task_list_keyboard(active)

        if tool == "create_task":
            result = action.get("result", {})
            if result.get("id"):
                return after_save_keyboard("task", result["id"])

        if tool == "save_note":
            result = action.get("result", {})
            if result.get("id"):
                return after_save_keyboard("note", result["id"])

        if tool == "save_user_preference":
            return profile_update_keyboard()

    return None


async def _download_telegram_file(bot: Bot, file_id: str) -> tuple[bytes, str]:
    """Download a file from Telegram by file_id. Returns (data, file_path)."""
    file = await bot.get_file(file_id)
    assert file.file_path is not None
    from io import BytesIO

    buf = BytesIO()
    await bot.download_file(file.file_path, buf)
    return buf.getvalue(), file.file_path


@router.message()
async def handle_message(
    message: Message, ai_client: AIClient, bot: Bot, transcriber: Transcriber
) -> None:
    user_id = message.from_user.id if message.from_user else 0

    # Handle voice messages
    if message.voice:
        logger.info("Received voice message from user %s", user_id)
        await message.answer("Transcribing...")
        try:
            audio_data, file_path = await _download_telegram_file(bot, message.voice.file_id)
            filename = file_path.rsplit("/", 1)[-1] if "/" in file_path else "voice.ogg"
            text = await transcriber.transcribe(audio_data, filename)
        except TranscriptionError:
            await message.answer("Couldn't transcribe that. Try again or send text.")
            return
        except Exception:
            logger.exception("Voice transcription failed for user %s", user_id)
            await message.answer("Transcription failed. Try again later.")
            return

        reply = await ai_client.chat(user_id, text)
        await message.answer(f"<i>[Transcription: {html.escape(text)}]</i>\n\n{md_to_telegram_html(reply)}")
        return

    # Handle audio files
    if message.audio:
        logger.info("Received audio file from user %s", user_id)
        await message.answer("Transcribing...")
        try:
            audio_data, file_path = await _download_telegram_file(bot, message.audio.file_id)
            filename = message.audio.file_name or (file_path.rsplit("/", 1)[-1] if "/" in file_path else "audio.mp3")
            text = await transcriber.transcribe(audio_data, filename)
        except TranscriptionError:
            await message.answer("Couldn't transcribe that. Try again or send text.")
            return
        except Exception:
            logger.exception("Audio transcription failed for user %s", user_id)
            await message.answer("Transcription failed. Try again later.")
            return

        reply = await ai_client.chat(user_id, text)
        await message.answer(f"<i>[Transcription: {html.escape(text)}]</i>\n\n{md_to_telegram_html(reply)}")
        return

    # Handle photos (images)
    if message.photo:
        logger.info("Received photo from user %s", user_id)
        await message.answer("Looking at this...")
        try:
            photo = message.photo[-1]
            image_data, file_path = await _download_telegram_file(bot, photo.file_id)
            ext = file_path.rsplit(".", 1)[-1].lower() if "." in file_path else "jpg"
            mime_map = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp"}
            mime_type = mime_map.get(ext, "image/jpeg")
            caption = message.caption or ""
            reply = await ai_client.chat_with_image(user_id, image_data, caption, mime_type)
        except Exception:
            logger.exception("Image processing failed for user %s", user_id)
            await message.answer("Couldn't analyze that image. Try again later.")
            return

        await message.answer(md_to_telegram_html(reply))
        return

    # Handle documents (PDF, DOCX, TXT, etc.)
    if message.document:
        logger.info("Received document from user %s: %s", user_id, message.document.file_name)
        filename = message.document.file_name or "document"
        lower_name = filename.lower()

        # Check if this is a supported document type
        supported_extensions = (".pdf", ".docx", ".txt", ".md", ".csv")
        # Also handle images sent as documents
        image_extensions = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")

        if any(lower_name.endswith(ext) for ext in image_extensions):
            # Image sent as document — use vision analysis
            await message.answer("Analyzing your image...")
            try:
                image_data, _ = await _download_telegram_file(bot, message.document.file_id)
                ext = lower_name.rsplit(".", 1)[-1]
                mime_map = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp"}
                mime_type = mime_map.get(ext, "image/jpeg")
                caption = message.caption or ""
                reply = await ai_client.chat_with_image(user_id, image_data, caption, mime_type)
            except Exception:
                logger.exception("Image document processing failed for user %s", user_id)
                await message.answer("Something went wrong while analyzing the image. Please try again later.")
                return
            await message.answer(md_to_telegram_html(reply))
            return

        if not any(lower_name.endswith(ext) for ext in supported_extensions):
            await message.answer(
                f"I can process PDF, DOCX, TXT, MD, CSV files, and images. "
                f"The file <b>{html.escape(filename)}</b> is not a supported format."
            )
            return

        await message.answer(f"Processing <b>{html.escape(filename)}</b>...")
        try:
            file_data, _ = await _download_telegram_file(bot, message.document.file_id)
            extracted = await extract_text_from_file(file_data, filename)
        except Exception:
            logger.exception("Document processing failed for user %s", user_id)
            await message.answer("Something went wrong while processing the document. Please try again later.")
            return

        if not extracted.strip():
            await message.answer(
                f"I couldn't extract any text from <b>{html.escape(filename)}</b>. "
                "The file may be empty, scanned (image-based PDF), or in an unsupported format."
            )
            return

        # Store the extracted text for follow-up questions
        ai_client.store_file_context(user_id, filename, extracted)

        # Send the extracted text to the AI with user's caption or a default prompt
        caption = message.caption or f"I've uploaded a document called '{filename}'. Please summarize it."
        prompt = f"[Document uploaded: {filename} — {len(extracted)} characters extracted]\n\n{extracted[:4000]}\n\n{caption}"
        reply = await ai_client.chat(user_id, prompt)
        await message.answer(md_to_telegram_html(reply))
        return

    # Handle text messages
    if not message.text:
        await message.answer(
            "I can process text, voice, audio, documents (PDF/DOCX/TXT), and images. Send me one of those!"
        )
        return

    logger.info("Received message from user %s", user_id)
    reply = await ai_client.chat(user_id, message.text)

    # Pick an inline keyboard based on what tools the AI used
    keyboard = _pick_keyboard(ai_client.pop_last_actions(user_id))
    await message.answer(md_to_telegram_html(reply), reply_markup=keyboard)

    # Check if the AI triggered an export — send the file
    pending = ai_client._pending_exports.pop(user_id, None)
    if pending:
        content, filename = pending
        doc = BufferedInputFile(content.encode("utf-8"), filename=filename)
        await message.answer_document(doc, caption="Here's your data export.")


@router.error()
async def handle_error(event: ErrorEvent) -> None:
    logger.error("Update %s caused error: %s", event.update, event.exception, exc_info=event.exception)
    if event.update.message:
        await event.update.message.answer("Something broke. Try again.")
