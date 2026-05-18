import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import MenuButtonWebApp, WebAppInfo

from src.ai import AIClient
from src.ai.embedder import Embedder
from src.ai.transcriber import Transcriber
from src.bot.callbacks import callback_router
from src.bot.handlers import router
from src.config import Config
from src.scheduler import ReminderScheduler
from src.storage import NotesDB
from src.storage.digest import DigestDB
from src.storage.embeddings import EmbeddingsDB
from src.storage.learning import LearningDB
from src.storage.reminders import RemindersDB
from src.storage.tasks import TasksDB
from src.web import WebFetcher
from src.webapp import start_webapp

logger = logging.getLogger(__name__)


async def start_bot(config: Config) -> None:
    os.makedirs(config.data_dir, exist_ok=True)
    db_path = os.path.join(config.data_dir, "notes.db")
    notes_db = NotesDB(db_path)
    await notes_db.init()

    learning_db_path = os.path.join(config.data_dir, "learning.db")
    learning_db = LearningDB(learning_db_path)
    await learning_db.init()

    reminders_db_path = os.path.join(config.data_dir, "reminders.db")
    reminders_db = RemindersDB(reminders_db_path)
    await reminders_db.init()

    tasks_db_path = os.path.join(config.data_dir, "tasks.db")
    tasks_db = TasksDB(tasks_db_path)
    await tasks_db.init()

    digest_db_path = os.path.join(config.data_dir, "digest.db")
    digest_db = DigestDB(digest_db_path)
    await digest_db.init()

    embeddings_db_path = os.path.join(config.data_dir, "embeddings.db")
    embeddings_db = EmbeddingsDB(embeddings_db_path)
    await embeddings_db.init()

    embedder = Embedder(
        api_base=config.litellm_api_base,
        api_key=config.litellm_api_key,
    )

    web_fetcher = WebFetcher()

    bot = Bot(
        token=config.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    # The agent is built here (not inside the Dispatcher block) so the web
    # server below can share this exact instance — voice and Telegram drive the
    # same brain and the same in-memory conversation history.
    ai_client = AIClient(
        config,
        notes_db,
        web_fetcher,
        learning_db,
        reminders_db,
        tasks_db,
        digest_db,
        embeddings_db,
        embedder,
    )

    # Start the web server when the Mini App OR the Alexa skill is configured.
    webapp_runner = None
    if config.webapp_url or config.alexa_enabled:
        allowed_origins: set[str] = set()
        if config.webapp_url:
            from urllib.parse import urlparse

            parsed = urlparse(config.webapp_url)
            allowed_origins = {f"{parsed.scheme}://{parsed.netloc}"}
        webapp_runner = await start_webapp(
            bot_token=config.telegram_bot_token,
            notes_db=notes_db,
            tasks_db=tasks_db,
            port=config.webapp_port,
            allowed_origins=allowed_origins,
            ai_client=ai_client,
            bot=bot,
            alexa_user_map=config.alexa_user_map,
            alexa_skill_id=config.alexa_skill_id,
            alexa_deadline=config.alexa_response_deadline,
        )
        if config.webapp_url:
            # Set the bot menu button to open the Mini App
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text="Notes & Tasks",
                        web_app=WebAppInfo(url=config.webapp_url),
                    )
                )
                logger.info("Mini App menu button set to %s", config.webapp_url)
            except Exception:
                logger.exception("Failed to set Mini App menu button")
        if config.alexa_enabled:
            logger.info(
                "Alexa skill endpoint enabled at POST /alexa (%d mapped user(s))",
                len(config.alexa_user_map),
            )

    scheduler = ReminderScheduler(bot, reminders_db)
    scheduler.set_digest_deps(digest_db, notes_db, tasks_db, reminders_db, learning_db)

    transcriber = Transcriber(
        api_base=config.litellm_api_base,
        api_key=config.litellm_api_key,
        model=config.whisper_model,
    )

    dp = Dispatcher()
    dp["ai_client"] = ai_client
    dp["notes_db"] = notes_db
    dp["reminders_db"] = reminders_db
    dp["tasks_db"] = tasks_db
    dp["digest_db"] = digest_db
    dp["learning_db"] = learning_db
    dp["transcriber"] = transcriber
    dp.include_router(callback_router)
    dp.include_router(router)

    logger.info("Starting Telegram bot (polling mode)...")
    scheduler.start()
    try:
        await dp.start_polling(bot)
    finally:
        if webapp_runner:
            await webapp_runner.cleanup()
        await scheduler.stop()
        await web_fetcher.close()
        await embeddings_db.close()
        await digest_db.close()
        await tasks_db.close()
        await reminders_db.close()
        await learning_db.close()
        await notes_db.close()
        await bot.session.close()
