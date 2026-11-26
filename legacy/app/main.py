import asyncio
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from .index import initialize_index
from .config import get_settings
from .database import Database
from .handlers import build_router
from .sources.coordinator import SearchCoordinator
from .sources.index import IndexConnector


async def run() -> None:
    settings = get_settings()
    if not settings.bot_token:
        raise RuntimeError("Не задан BOT_TOKEN. Создайте .env на основе .env.example.")
    catalog_path = Path(__file__).resolve().parent.parent / "data" / "catalog.json"
    database = Database(settings.database_path)
    catalog = initialize_index(settings, catalog_path)
    coordinator = SearchCoordinator([IndexConnector(catalog)], cache_ttl_seconds=0)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(build_router(catalog, database, coordinator))
    try:
        await dispatcher.start_polling(bot)
    finally:
        database.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
