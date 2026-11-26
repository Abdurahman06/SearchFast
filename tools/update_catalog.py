"""Ежедневное обновление каталога: обход сайтов поставщиков → прайсы → синхронизация базы.

    python -X utf8 tools/update_catalog.py              # полный цикл (обход ~1 ч при паузе 1 с между запросами)
    python -X utf8 tools/update_catalog.py --no-crawl   # только пересобрать прайсы из уже собранного и синхронизировать

Обход соблюдает robots.txt и ограничение частоты запросов (настройки в legacy/data/stores.network.json).
После синхронизации формируются уведомления подписчикам, а запущенный сервер сам пересоберёт индекс
в течение 5 минут. Для регулярного запуска — cron (Linux) или Планировщик заданий (Windows), раз в сутки ночью.
"""

from __future__ import annotations

import argparse
import os
import shutil
from datetime import datetime
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEGACY = ROOT / "legacy"
CRAWL_DB = LEGACY / "data" / "network.sqlite3"
FEEDS = ROOT / "data" / "real_nov"


def run(cmd: list[str], cwd: Path, env: dict | None = None) -> None:
    print("→", " ".join(str(c) for c in cmd[2:]), flush=True)
    subprocess.run(cmd, cwd=cwd, env={**os.environ, "PYTHONUTF8": "1", **(env or {})}, check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-crawl", action="store_true", help="не обходить сайты, использовать собранное")
    args = ap.parse_args()
    py = [sys.executable, "-X", "utf8"]
    if not args.no_crawl:
        # Обход возобновляет незаконченную очередь и пропускает уже посещённые карточки.
        # Для обновления цен нужен полный проход, поэтому сохранённая очередь убирается в архив.
        state = LEGACY / "data" / "crawl-state"
        if state.exists() and any(state.iterdir()):
            shutil.move(str(state), str(state.with_name(f"crawl-state-{datetime.now():%Y%m%d-%H%M}")))
        run(py + ["-m", "app.refresh", "--once"], LEGACY,
            {"STORES_PATH": "data/stores.network.json", "DATABASE_PATH": str(CRAWL_DB), "DEMO_MODE": "false"})
    run(py + [str(ROOT / "tools" / "import_legacy.py"), str(CRAWL_DB), str(FEEDS)], ROOT)
    run(py + [str(ROOT / "tools" / "sync_feeds.py"), str(FEEDS / "feeds.json")], ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
