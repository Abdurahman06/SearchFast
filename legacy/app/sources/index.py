import asyncio

from .base import SourceResult


class IndexConnector:
    name = 'sqlite-index'

    def __init__(self, repository):
        self.repository = repository

    async def search(self, query, criteria):
        products, sellers = await asyncio.to_thread(self.repository.snapshot)
        warnings = []
        if not products:
            warnings.append('Индекс пуст. Настройте магазины и запустите обновление каталога.')
        if any(o.is_demo for p in products for o in p.offers):
            warnings.append('В выдаче могут быть демонстрационные предложения: это не реальные цены магазинов.')
        for status in await asyncio.to_thread(self.repository.status):
            if status['source'] != 'demo' and status['warnings']:
                name = next((s.name for s in sellers if s.id == status['source']), 'Один из магазинов')
                warnings.append(f'{name}: каталог проверен частично. Подробности — в отчёте обновления.')
        return SourceResult(self.name, products, sellers, total_candidates=len(products), warnings=warnings)
