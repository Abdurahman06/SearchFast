"""Экспорт каталога прототипа (SQLite краулера) в формат прайсов SearchFast v2.

Каждый магазин становится отдельным поставщиком (JSON-файл), категория
определяется классификатором по названию. Дата проверки цены и ссылка на
карточку переносятся из источника — старые цены не выдаются за свежие.

    python -X utf8 tools/import_legacy.py legacy/data/app.sqlite3 data/real
    python -X utf8 tools/sync_feeds.py data/real/feeds.json
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.classify import classify  # noqa: E402

STOCK = {"in_stock": "в наличии", "preorder": "под заказ", "out_of_stock": "нет", "unknown": ""}
SKIP_CHARS = {"страна бренда", "страна производитель", "цвет", "use_cases"}


_MPN_IN_BRACKETS = re.compile(r"[\[(]([A-Z0-9][A-Z0-9\-/._]{4,})(?:/[A-Z0-9\-]+)?[\])]", re.IGNORECASE)
_MPN_TOKEN = re.compile(r"(?<![\w-])([A-Z]{1,5}-?[A-Z0-9]*\d[A-Z0-9\-/]{2,})(?![\w-])")


def guess_mpn(title: str) -> str:
    """Артикул производителя из названия: «[WD10PURZ]», «(ST10000VN000)», «DHI-NVR4216-16P-4KS3».
    Токен должен содержать и буквы, и цифры; размеры («2.8mm», «305м», «2TB») отсекаются."""
    m = _MPN_IN_BRACKETS.search(title)
    if m and re.search(r"\d", m.group(1)) and re.search(r"[A-Za-z]", m.group(1)):
        return m.group(1)
    for m in _MPN_TOKEN.finditer(title):
        tok = m.group(1)
        if re.fullmatch(r"\d+(?:[.,]\d+)?(?:MM|TB|GB|M|W|V)", tok, re.IGNORECASE):
            continue
        if sum(ch.isdigit() for ch in tok) >= 2 and len(tok) >= 5:
            return tok
    return ""


def slug(name: str) -> str:
    s = re.sub(r"[^\w]+", "_", name.lower()).strip("_")
    return s[:40] or "seller"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("sqlite", help="путь к app.sqlite3 прототипа")
    ap.add_argument("out", help="папка для прайсов")
    ap.add_argument("--all", action="store_true", help="экспортировать и товары вне предметной области")
    args = ap.parse_args()

    src = sqlite3.connect(f"file:{args.sqlite}?mode=ro", uri=True)
    chars: dict[str, list[str]] = collections.defaultdict(list)
    for pid, name, value, unit in src.execute(
            "SELECT product_id, parameter_name, parameter_value, parameter_unit FROM product_characteristics"):
        if name not in SKIP_CHARS:
            chars[pid].append(f"{name}: {value}{(' ' + unit) if unit else ''}")

    rows = src.execute(
        """SELECT s.name, o.id, p.id, p.brand, p.model, p.description, o.price, o.currency, o.availability,
                  o.url, coalesce(nullif(o.last_checked_at, ''), o.updated_at), o.condition, o.is_demo
           FROM offers o JOIN products p ON p.id = o.product_id JOIN sellers s ON s.id = o.seller_id""").fetchall()

    # Некоторые сайты ставят в разметке «б/у» всем товарам подряд (ошибка шаблона): если магазин
    # помечает так больше половины позиций, разметке состояния не доверяем — решает название.
    seller_cond: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        seller_cond[r[0]][0] += r[11] == "used"
        seller_cond[r[0]][1] += 1
    used_share = {k: u / t for k, (u, t) in seller_cond.items() if t}

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    by_seller: dict[str, list[dict]] = collections.defaultdict(list)
    stats: collections.Counter = collections.Counter()
    for seller, oid, pid, brand, model, desc, price, cur, avail, url, checked, cond, demo in rows:
        if demo:
            continue
        if (cond == "used" and used_share.get(seller, 0) < 0.5) or re.search(r"\[б/у\]|б/у", model or "", re.IGNORECASE):
            stats["skip_used"] += 1
            continue
        cat = classify(model or "", desc or "")
        stats[cat or "вне области"] += 1
        if cat is None and not args.all:
            continue
        description = (desc or "").strip()
        if description.lower().startswith("интернет-магазин"):
            description = ""                     # заглушка вместо описания
        if chars.get(pid):
            description = (description + ". " if description else "") + "; ".join(chars[pid])
        by_seller[seller].append({
            "sku": oid, "title": model, "description": description, "brand": (brand or "").strip(),
            "mpn": guess_mpn(model or ""),
            "price": str(price), "currency": cur, "stock": STOCK.get(avail, ""), "url": url,
            "checked_at": checked, "category": cat or "",
        })

    feeds = []
    for seller, items in sorted(by_seller.items()):
        fname = f"{slug(seller)}.json"
        (out / fname).write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        feeds.append({
            "supplier": seller, "path": fname, "format": "json", "encoding": "utf-8",
            "columns": {k: k for k in ("sku", "title", "description", "brand", "mpn", "price", "stock", "url",
                                       "checked_at", "category")},
            "classify": True,
        })
    tiers_path = out / "brand_tiers.json"
    tiers = json.loads(tiers_path.read_text(encoding="utf-8")) if tiers_path.exists() else {}
    config = {
        "_note": "Реальный каталог магазинов Крыма из прототипа (краулер). Цены — на дату checked_at, "
                 "перед демонстрацией обновить краулером.",
        "feeds": feeds,
        "brand_tiers": {k: v for k, v in tiers.items() if not k.startswith("_")},
    }
    (out / "feeds.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Поставщиков: {len(feeds)}, позиций: {sum(len(v) for v in by_seller.values())}")
    for k, v in stats.most_common():
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
