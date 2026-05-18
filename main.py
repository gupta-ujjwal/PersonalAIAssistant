import asyncio
import logging
import sys

from src.config import Config
from src.bot.bot import start_bot


def main() -> None:
    config = Config.from_env()

    logging.basicConfig(
        level=getattr(logging, config.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )

    asyncio.run(start_bot(config))


if __name__ == "__main__":
    main()
