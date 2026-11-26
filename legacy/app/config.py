from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    bot_token: str
    database_path: Path
    city: str
    yandex_maps_api_key: str
    avito_feed_url: str
    source_refresh_minutes: int
    local_site_search_urls: tuple[str, ...]
    stores_path: Path = Path('data/stores.json')
    demo_mode: bool = False


def get_settings() -> Settings:
    token = os.getenv("BOT_TOKEN", "").strip()
    database_path = Path(os.getenv("DATABASE_PATH", "data/app.sqlite3"))
    return Settings(
        bot_token=token,
        database_path=database_path,
        city=os.getenv("SOURCE_CITY", "Симферополь"),
        yandex_maps_api_key=os.getenv("YANDEX_MAPS_API_KEY", "").strip(),
        avito_feed_url=os.getenv("AVITO_FEED_URL", "").strip(),
        source_refresh_minutes=int(os.getenv("SOURCE_REFRESH_MINUTES", "30")),
        local_site_search_urls=tuple(item.strip() for item in os.getenv("LOCAL_SITE_SEARCH_URLS", "").split(",") if item.strip()),
        stores_path=Path(os.getenv('STORES_PATH', 'data/stores.json')),
        demo_mode=os.getenv('DEMO_MODE', 'false').lower() in {'true', '1', 'yes'},
    )
