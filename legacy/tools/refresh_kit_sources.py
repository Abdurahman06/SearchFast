"""Targeted refresh for the CCTV pilot; leaves broad discovery queues intact."""
import asyncio
import logging
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.database import Database
from app.refresh_lock import SourceLock
from app.sources.external import CrawlRobots
from app.sources.registry import build_connectors

ROOTS = {
    'store:komtek-simferopol': [
        '/audio-video-i-avto-tehnika/videonablyudenie/ip-kamery/',
        '/audio-video-i-avto-tehnika/videonablyudenie/videoregistratory-nvr-setevye-ip/',
        '/setevoe-oborudovanie/aktivnoe-setevoe-oborudovanie/kommutatory-switch/',
        '/setevoe-oborudovanie/passivnoe-setevoe-oborudovanie/vitaya-para/',
        '/setevoe-oborudovanie/passivnoe-setevoe-oborudovanie/konnektory-kolpachki-itp/',
        '/kompyutery/komplektuyuschie-dlya-kompyuterov/zhestkie-diski/',
    ],
    'store:ksk-simferopol': [
        '/catalog/setevoe_oborudovanie/kommutatory/',
        '/catalog/setevoe_oborudovanie/kabel_vitaya_para/',
        '/catalog/setevoe_oborudovanie/konnektora/',
        '/catalog/komplektuyushchie_dlya_kompyutera/zhestkie_diski/',
    ],
}


async def main():
    settings = get_settings()
    async def update(connector):
        db = Database(settings.database_path)
        try:
            with SourceLock(db.path, connector.name):
                host = connector.seller.website.rstrip('/')
                urls = set()
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25),
                        headers={'User-Agent': 'AppResearchBot/0.2'}) as session:
                    async with session.get(host+'/robots.txt', allow_redirects=False) as response:
                        if response.status not in (200, 404, 410):
                            raise RuntimeError('robots.txt недоступен')
                        rules = CrawlRobots()
                        rules.parse((await response.text()).splitlines() if response.status == 200 else [])
                    for path in ROOTS[connector.name]:
                        url = host+path
                        if not rules.can_fetch('AppResearchBot', url):
                            continue
                        await asyncio.sleep(max(1, rules.crawl_delay('AppResearchBot') or 0))
                        async with session.get(url, allow_redirects=False) as response:
                            if response.status != 200:
                                continue
                            soup = BeautifulSoup(await response.text(), 'html.parser')
                        for a in soup.select('a[href]'):
                            if 'product-title' in a.get('class', []) or re.fullmatch(r'/catalog/.+/\d+/', a['href']):
                                urls.add(urljoin(url, a['href']).split('#')[0])
                logging.info('%s: найдено %d карточек для пилота', connector.name, len(urls))
                result = await connector.verify_urls(sorted(urls))
                result.warnings.append('Целевое обновление оборудования для комплекта; общий каталог продолжает отдельный обход.')
                db.save_source_result(result)
                logging.info('%s: сохранено %d карточек', connector.name, len(result.products))
        finally:
            db.close()
    await asyncio.gather(*(update(c) for c in build_connectors(settings) if c.name in ROOTS))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    asyncio.run(main())
