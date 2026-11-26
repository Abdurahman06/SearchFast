"""Shared persistent catalog for the bot and HTTP API; no network on reads."""
from pathlib import Path

from .catalog import CatalogRepository
from .database import Database


class IndexRepository:
    def __init__(self, path: str | Path, include_demo: bool = True):
        self.path = Path(path)
        self.include_demo = include_demo

    def snapshot(self):
        database = Database(self.path)
        try:
            database.connection.execute('BEGIN')
            return database.read_catalog(self.include_demo)
        finally:
            database.close()

    def all(self):
        return self.snapshot()[0]

    def sellers(self):
        return self.snapshot()[1]

    def status(self):
        database = Database(self.path)
        try:
            return [row for row in database.source_status()
                    if self.include_demo or row['source'] != 'demo']
        finally:
            database.close()


def initialize_index(settings, catalog_path):
    database = Database(settings.database_path)
    try:
        if settings.demo_mode:
            catalog = CatalogRepository(catalog_path)
            for product in catalog.all():
                for offer in product.offers:
                    offer.is_demo = True
                    offer.source = 'demo'
            database.save_catalog(catalog)
    finally:
        database.close()
    return IndexRepository(settings.database_path, settings.demo_mode)
