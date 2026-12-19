import logging

from sqlalchemy.ext.asyncio import create_async_engine

from bot.client import CompBot
from bot.config import get_settings


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    bot = CompBot(settings, engine)
    bot.run(settings.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
