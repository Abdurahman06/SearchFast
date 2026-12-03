"""Повторное извлечение характеристик текущими правилами (после их улучшения), цены не трогаются.

    python -X utf8 tools/reextract.py                       # все категории
    python -X utf8 tools/reextract.py net.wifi power.psu    # только указанные

Запущенный сервер подхватит новые характеристики при следующей пересборке индекса
(или после перезапуска).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from searchfast.db import connect, reextract  # noqa: E402

if __name__ == "__main__":
    with connect() as conn:
        items, products = reextract(conn, sys.argv[1:] or None)
    print(f"Переизвлечено позиций: {items}, товаров: {products}")
