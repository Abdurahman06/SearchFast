"""Background source refresh job.

Run this process from Task Scheduler/systemd/cron. User requests stay on the
local index and do not wait for a complete crawl.
"""
import asyncio
import os
import argparse
import logging
from contextlib import nullcontext, suppress
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from pathlib import Path
from time import monotonic

from .config import get_settings
from .database import Database
from .index import initialize_index
from .sources.base import SourceResult
from .search import parse_query
from .sources.registry import build_connectors
from .refresh_lock import SourceLock


class SourceRefreshService:
    def __init__(self, connectors, database: Database):
        self.connectors = connectors
        self.database = database

    async def refresh(self, query: str, connectors=None):
        async def perform(connector):
            verification_warnings = []
            if hasattr(connector, 'verify_urls') and hasattr(self.database, 'verification_urls'):
                urls = self.database.verification_urls(connector.name, limit=100)
                if urls:
                    try:
                        checked = await connector.verify_urls(urls)
                    except Exception as exc:
                        checked = SourceResult(connector.name, warnings=[f'Ошибка проверки карточек: {exc}'])
                    self.database.save_source_result(checked)
                    verification_warnings = checked.warnings
                    logging.info('%s: повторно проверено карточек %s', connector.name, checked.scanned_pages)
            try:
                result = await connector.search(query, parse_query(query))
            except Exception as exc:
                result = SourceResult(connector.name, warnings=[f'Ошибка обновления: {exc}'])
            result.warnings = list(dict.fromkeys(verification_warnings + result.warnings))
            self.database.save_source_result(result)
            if hasattr(connector, 'commit_checkpoint'):
                connector.commit_checkpoint()
            logging.info('%s: проверено страниц %s, товаров %s; %s', result.source,
                         result.scanned_pages, len(result.products), '; '.join(result.warnings) or 'без ошибок')
            return result
        async def update(connector):
            try:
                guard = SourceLock(self.database.path, connector.name) if hasattr(self.database, 'path') else nullcontext()
                with guard:
                    return await perform(connector)
            except RuntimeError as exc:
                if str(exc) != 'Магазин уже обновляется другим процессом':
                    raise
                logging.warning('%s: %s', connector.name, exc)
                return SourceResult(connector.name, warnings=[str(exc)])
        return await asyncio.gather(*(update(connector) for connector in (self.connectors if connectors is None else connectors)))

    async def run_forever(self, queries: list[str], interval_minutes: int, on_phase=None,
                          discovery_pause_seconds: int = 60):
        # Independent shop loops: a slow host cannot hold back other queues.
        due = {c.name: None for c in self.connectors}

        def report_phase():
            if not on_phase:
                return
            if any(value is None for value in due.values()):
                on_phase('running', '')
            else:
                seconds = max(0, min(due.values()) - monotonic())
                on_phase('waiting', (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat())

        async def follow(connector):
            while True:
                due[connector.name] = None
                report_phase()
                successful = False
                for query in queries:
                    results = await self.refresh(query, [connector])
                    successful |= any(o.status == 'found' for r in results for o in r.observations)
                draining = successful and getattr(connector, 'pending_pages', 0) > 0
                delay = max(10, discovery_pause_seconds) if draining else max(1, interval_minutes) * 60
                due[connector.name] = monotonic() + delay
                report_phase()
                await asyncio.sleep(delay)

        tasks = [asyncio.create_task(follow(c)) for c in self.connectors]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def run(once: bool = False, max_pages: int | None = None, store_ids: list[str] | None = None) -> None:
    settings = get_settings()
    catalog_path = Path(__file__).resolve().parent.parent / 'data' / 'catalog.json'
    initialize_index(settings, catalog_path)
    database = Database(settings.database_path)
    service = SourceRefreshService(build_connectors(settings, catalog_path), database)
    if store_ids:
        requested = {('store:' + value) if not value.startswith('store:') else value for value in store_ids}
        available = {connector.name for connector in service.connectors}
        if requested - available:
            database.close()
            raise ValueError('Неизвестные магазины: ' + ', '.join(sorted(requested - available)))
        service.connectors = [c for c in service.connectors if c.name in requested]
    if max_pages is not None:
        if max_pages < 1:
            raise ValueError('--max-pages должен быть положительным')
        for connector in service.connectors:
            connector.plan.max_pages = max_pages
    queries = [item.strip() for item in os.getenv('SOURCE_REFRESH_QUERIES', 'технические товары').split('|') if item.strip()]
    worker_guard = SourceLock(database.path, '__background_worker__') if not once else nullcontext()
    try:
        worker_guard.__enter__()
    except Exception:
        database.close()
        raise
    worker_id = f'{os.getpid()}-{uuid4().hex[:8]}'
    state = ['running', '']
    def on_phase(phase, next_run_at):
        state[:] = [phase, next_run_at]
        database.worker_heartbeat(worker_id, 'once' if once else 'automatic', *state)
    async def heartbeat():
        while True:
            database.worker_heartbeat(worker_id, 'once' if once else 'automatic', *state)
            await asyncio.sleep(30)
    on_phase('running', '')
    pulse = asyncio.create_task(heartbeat())
    try:
        if not service.connectors:
            logging.warning('Магазины не настроены. Заполните %s; пример: data/stores.example.json', settings.stores_path)
            return
        # Catalog roots cover the shop independently of individual user queries.
        if not any('{query}' in c.template for c in service.connectors):
            queries = ['']
        if once:
            for query in queries:
                await service.refresh(query)
        else:
            await service.run_forever(queries, settings.source_refresh_minutes, on_phase,
                                      int(os.getenv('SOURCE_DISCOVERY_PAUSE_SECONDS', '60')))
    finally:
        pulse.cancel()
        with suppress(asyncio.CancelledError):
            await pulse
        on_phase('stopped', '')
        worker_guard.__exit__(None, None, None)
        database.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Обновить бесплатный каталог магазинов')
    parser.add_argument('--once', action='store_true', help='Один проход без постоянного цикла')
    parser.add_argument('--max-pages', type=int, help='Лимит страниц на магазин для проверочного обхода')
    parser.add_argument('--store', action='append', help='ID магазина из stores.json; можно повторить')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    args = parser.parse_args()
    asyncio.run(run(args.once, args.max_pages, args.store))
