"""Синхронизация прайсов поставщиков с базой.

    python -X utf8 tools/sync_feeds.py data/demo/feeds.json            # один проход
    python -X utf8 tools/sync_feeds.py data/demo/feeds.json --loop 3600 # каждый час
    python -X utf8 tools/sync_feeds.py data/demo/feeds.json --reset    # пересоздать базу

Для постоянной работы запускайте один проход по расписанию: cron (Linux) или
Планировщик заданий (Windows). Режим --loop удобен для демонстрации.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.app_store import ensure_schema, scan_subscriptions  # noqa: E402
from searchfast.db import connect, init_db, load_feed_config, sync_feed  # noqa: E402

STOCK_RU = {"in_stock": "в наличии", "low": "мало", "on_order": "под заказ",
            "out_of_stock": "нет в наличии", "unknown": "не указано", "removed_from_feed": "не было в прайсе"}


def run_once(config: str, reset: bool = False) -> None:
    feeds, tiers = load_feed_config(config)
    with connect() as conn:
        if init_db(conn, reset=reset):
            print("База создана: схема и справочники загружены.")
        for cfg in feeds:
            t0 = time.perf_counter()
            r = sync_feed(conn, cfg, tiers)
            ms = (time.perf_counter() - t0) * 1000
            if r.status == "skipped":
                print(f"[{cfg.supplier}] файл не изменился — цены подтверждены ({ms:.0f} мс)")
                continue
            print(f"[{cfg.supplier}] строк {r.rows_total}: новых {r.rows_new}, изменённых {r.rows_changed}, "
                  f"без изменений {r.rows_unchanged}, ошибок {r.rows_failed}, снято с продажи {r.rows_removed} "
                  f"({ms:.0f} мс)")
            for sku, old, new in r.price_changes:
                print(f"    цена {sku}: {old:,.0f} → {new:,.0f} ₽".replace(",", " "))
            for sku, old, new in r.stock_changes:
                print(f"    наличие {sku}: {STOCK_RU.get(old, old)} → {STOCK_RU.get(new, new)}")
            for sku in r.removed_skus:
                print(f"    снято {sku}: позиции больше нет в прайсе")
            if r.warning:
                print(f"    ВНИМАНИЕ: {r.warning}")
        ensure_schema(conn)
        n = scan_subscriptions(conn)
        if n:
            print(f"Уведомлений для подписчиков: {n} (бот отправит их в течение минуты)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Загрузка и обновление прайсов поставщиков")
    ap.add_argument("config")
    ap.add_argument("--loop", type=int, metavar="СЕКУНД", help="повторять с интервалом")
    ap.add_argument("--reset", action="store_true", help="удалить и создать базу заново")
    args = ap.parse_args()
    run_once(args.config, args.reset)
    while args.loop:
        print(f"Следующая синхронизация через {args.loop} с ({datetime.now():%H:%M:%S})")
        time.sleep(args.loop)
        run_once(args.config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
