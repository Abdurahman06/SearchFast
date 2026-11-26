"""Inspect public markup and robots rules before configuring a shop."""
import asyncio
import json
import sys
import hashlib
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.sources.external import CrawlRobots, _PageParser


async def probe(url):
    host = urlparse(url).netloc
    folder = Path('data/source-probes') / host
    folder.mkdir(parents=True, exist_ok=True)
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(timeout=timeout, headers={'User-Agent': 'AppResearchBot/0.2'}, trust_env=True) as session:
        try:
            async with session.get(urljoin(url, '/robots.txt'), allow_redirects=False) as r:
                robots_text = await r.text(errors='replace')
                status = r.status
            (folder / 'robots.txt').write_text(robots_text, encoding='utf-8')
            if status not in (200, 404, 410):
                print(json.dumps({'host':host,'robots_status':status}), flush=True)
                return
            rules = CrawlRobots()
            lines = robots_text.splitlines() if status == 200 else []
            first = next((s.lower() for s in lines if s.strip() and not s.startswith('#')), '')
            if first.startswith(('allow:', 'disallow:')):
                lines.insert(0,'User-agent: *')
            rules.parse(lines)
            if not rules.can_fetch('AppResearchBot', url):
                print(json.dumps({'host':host,'blocked_by_robots':True}), flush=True)
                return
            await asyncio.sleep(max(1,rules.crawl_delay('AppResearchBot') or 0))
            async with session.get(url, allow_redirects=False) as r:
                html = await r.text(errors='replace')
                status, redirect = r.status, r.headers.get('Location')
            (folder / 'page.html').write_text(html, encoding='utf-8')
            (folder / (hashlib.sha256(url.encode()).hexdigest()[:10] + '.html')).write_text(html, encoding='utf-8')
            parser = _PageParser(); parser.feed(html)
            links = sorted({urljoin(url,s) for s in parser.links if urlparse(urljoin(url,s)).netloc == host})
            (folder / 'links.json').write_text(json.dumps(links,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({'host':host, 'status':status,'redirect':redirect,'jsonld':len(parser.jsonld),
                              'microdata':html.count('itemprop'), 'sitemaps':rules.site_maps(), 'links':links[:12]}, ensure_ascii=True),flush=True)
            if 'sitemap' in url:
                from xml.etree import ElementTree
                tree=ElementTree.fromstring(html)
                locations=[n.text for n in tree.iter() if n.tag.rsplit('}',1)[-1]=='loc']
                print(json.dumps({'url':url,'loc_count':len(locations),'loc_sample':locations[:8]}),flush=True)
        except Exception as exc:
            print(json.dumps({'host':host,'error':str(exc)},ensure_ascii=True),flush=True)


if __name__ == '__main__':
    async def main():
        await asyncio.gather(*(probe(url) for url in sys.argv[1:]))
    asyncio.run(main())
