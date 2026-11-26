import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.refresh import SourceRefreshService
from app.sources.base import PageObservation, SourceResult


class DiscoveryScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_healthy_unfinished_shop_continues_while_another_host_is_slow(self):
        shops = [SimpleNamespace(name=name, pending_pages=pending) for name, pending in
                 [('unfinished', 100), ('complete', 0), ('unavailable', 200), ('slow', 100)]]
        service = SourceRefreshService(shops, None)
        calls, waits = [], []
        twice, parked = asyncio.Event(), asyncio.Event()
        original_sleep = asyncio.sleep

        async def refresh(query, connectors):
            c = connectors[0]
            calls.append(c.name)
            if c.name == 'slow':
                await parked.wait()
            return [SourceResult(c.name, observations=[PageObservation('https://shop/item',
                    'error' if c.name == 'unavailable' else 'found')])]

        async def sleep(seconds):
            waits.append(seconds)
            if seconds == 60 and calls.count('unfinished') == 1:
                await original_sleep(0)
                return
            if calls.count('unfinished') == 2:
                twice.set()
            await parked.wait()

        with patch.object(service, 'refresh', refresh), patch('app.refresh.asyncio.sleep', sleep):
            task = asyncio.create_task(service.run_forever([''], 30, discovery_pause_seconds=60))
            try:
                await asyncio.wait_for(twice.wait(), timeout=2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(calls.count('unfinished'), 2)
        for name in ['complete', 'unavailable', 'slow']:
            self.assertEqual(calls.count(name), 1)
        self.assertEqual(sorted(waits), [60, 60, 1800, 1800])

    async def test_empty_catalog_or_failed_source_keeps_normal_retry_interval(self):
        service = SourceRefreshService([SimpleNamespace(name='s', pending_pages=500)], None)
        waits = []

        async def refresh(query, connectors):
            return [SourceResult('s', scanned_pages=20)]

        async def sleep(seconds):
            waits.append(seconds)
            raise asyncio.CancelledError

        with patch.object(service, 'refresh', refresh), patch('app.refresh.monotonic', lambda: 0), \
                patch('app.refresh.asyncio.sleep', sleep):
            with self.assertRaises(asyncio.CancelledError):
                await service.run_forever([''], 30)
        self.assertEqual(waits, [1800])


if __name__ == '__main__':
    unittest.main()
