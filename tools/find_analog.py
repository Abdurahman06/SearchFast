"""Подбор аналогов по артикулу или по описанию — консольная демонстрация.

    python -X utf8 tools/find_analog.py data/demo/feeds.json --sku ABR-SFP-LX20
    python -X utf8 tools/find_analog.py data/demo/feeds.json --category net.sfp \
        --text "SFP 1310нм 20км LC DDM совместим с Cisco"
    python -X utf8 tools/find_analog.py data/demo/feeds.json --sku ABR-SFP-LX20 --weights price=0.7,tech=0.3
    python -X utf8 tools/find_analog.py --db --sku ABR-SFP-LX20      # из PostgreSQL (после sync_feeds.py)
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.analogs import (COMPATIBLE, DEFAULT_GROUP_WEIGHTS, NEEDS_CHECK, OK, Item,  # noqa: E402
                                find_analogs, original_gaps)
from searchfast.dictionary import BRAND_TIERS, attribute, category  # noqa: E402
from searchfast.extract_rules import as_dict, extract  # noqa: E402
from searchfast.ingest import load_feeds, merge_by_mpn  # noqa: E402
from searchfast.analogs import _show  # noqa: E402
from searchfast.text import mpn_norm  # noqa: E402

STOCK_RU = {"in_stock": "в наличии", "low": "мало", "on_order": "под заказ",
            "out_of_stock": "нет в наличии", "unknown": "наличие не указано"}
TIER_RU = {t.code: t.label_ru.split(" (")[0] for t in BRAND_TIERS}


def money(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " ₽"


def parse_weights(s: str | None) -> dict[str, float]:
    if not s:
        return dict(DEFAULT_GROUP_WEIGHTS)
    out = {}
    for part in s.split(","):
        k, _, v = part.partition("=")
        if k.strip() not in DEFAULT_GROUP_WEIGHTS:
            raise SystemExit(f"неизвестная группа весов {k!r}; допустимо: {', '.join(DEFAULT_GROUP_WEIGHTS)}")
        out[k.strip()] = float(v)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Подбор совместимых аналогов среди прайсов поставщиков")
    ap.add_argument("config", nargs="?", help="JSON с описанием прайсов (см. data/demo/feeds.json)")
    ap.add_argument("--db", action="store_true", help="читать каталог из PostgreSQL, а не из файлов")
    ap.add_argument("--sku", help="артикул производителя оригинала")
    ap.add_argument("--text", help="описание оригинала, если его нет в прайсах")
    ap.add_argument("--category", help="категория для --text, например net.sfp")
    ap.add_argument("--weights", help="веса групп: price=0.35,tech=0.30,brand_tier=0.15,warranty=0.10,lead_time=0.10")
    ap.add_argument("--missing", default="worst", choices=["worst", "exclude_item", "exclude_criterion"])
    ap.add_argument("--fresh-days", type=int, default=7, help="не использовать цены старше N дней (по умолчанию 7)")
    args = ap.parse_args()

    t0 = time.perf_counter()
    if args.db:
        from searchfast.db import connect, load_items
        with connect() as conn:
            items, mpns = load_items(conn)
        raw_items, report = items, None
    elif args.config:
        raw_items, mpns = load_feeds(args.config)
        items, report = merge_by_mpn(raw_items, mpns)
    else:
        raise SystemExit("укажите файл конфигурации прайсов или --db")
    t_load = time.perf_counter() - t0

    original: Item | None = None
    if args.sku:
        key = mpn_norm(args.sku)
        matches = [it for it in items if it.id == f"mpn:{key}" or mpns.get(it.id) == key]
        if not matches:   # артикул может быть только в названии
            matches = [it for it in items if key and key in mpn_norm(it.title)]
        if matches:
            original = max(matches, key=lambda it: len(it.attrs))
    if original is None and args.text:
        if not args.category:
            raise SystemExit("для --text укажите --category")
        original = Item("query", args.category, args.text, as_dict(extract(args.text, args.category)))
    if original is None:
        raise SystemExit(f"артикул {args.sku!r} не найден в прайсах; задайте описание через --text и --category")

    t1 = time.perf_counter()
    candidates = [it for it in items if it.category == original.category]
    ranking, incompatible = find_analogs(original, candidates, parse_weights(args.weights), args.missing,
                                         include_incompatible=True, fresh_days=args.fresh_days)
    if args.fresh_days != 7:
        print(f"ВНИМАНИЕ: разрешены цены возрастом до {args.fresh_days} дн. — это не актуальные цены.")
    t_rank = time.perf_counter() - t1

    cat = category(original.category)
    if report is None:
        print(f"Товаров в базе: {len(items)}; чтение {t_load * 1000:.0f} мс, подбор {t_rank * 1000:.1f} мс")
    else:
        print(f"Загружено позиций: {len(raw_items)}, товаров после сопоставления: {len(items)}"
              f" (объединено {report.merged_items}); загрузка {t_load * 1000:.0f} мс, подбор {t_rank * 1000:.1f} мс")
        for pid, codes in report.conflicts.items():
            print(f"  ! расхождение данных поставщиков у {pid}: {', '.join(codes)}")
    print()
    print(f"ОРИГИНАЛ: {original.brand or ''} {original.title}")
    if original.offers:
        for o in original.offers:
            print(f"  {o.supplier}: {money(o.price)}, {STOCK_RU[o.stock_status]}")
    crit = [ca for ca in cat.attributes if ca.critical]
    print("  Критичные ТТХ: " + "; ".join(
        f"{attribute(a.attribute).name_ru}: {_show(a.attribute, original.attrs.get(a.attribute))}" for a in crit
        if original.attrs.get(a.attribute) is not None or a.required))
    gaps = original_gaps(original)
    if gaps:
        print("  ! У оригинала не указаны: " + ", ".join(attribute(g).name_ru for g in gaps)
              + " — по ним аналоги не проверялись, сверьте вручную")
    print()

    def show(v) -> None:
        o = v.offer
        tier = TIER_RU.get(v.item.brand_tier or "", "уровень не оценён")
        extra = []
        if o.warranty_months:
            extra.append(f"гарантия {o.warranty_months} мес")
        if o.lead_time_days is not None:
            extra.append(f"срок {o.lead_time_days} дн")
        print(f" {v.rank}. C*={v.closeness:.3f}  {v.item.brand} — {v.item.title}")
        date = f" · цена на {o.checked_at:%d.%m.%Y}" if o.checked_at else ""
        print(f"    {money(o.price)} · {o.supplier} · {STOCK_RU[o.stock_status]} · {tier}{date}"
              + (" · " + ", ".join(extra) if extra else ""))
        for c in v.problems:
            print(f"    ? {c.message}")
        for c in v.warnings:
            print(f"    ! {c.message}")
        if v.dominated_by:
            names = {it.id: f"{it.brand} {it.title[:40]}" for it in items}
            print(f"    уступает по всем критериям: {'; '.join(names.get(i, i) for i in v.dominated_by)}")
        if v.imputed:
            print(f"    неизвестно (взято худшее значение): {', '.join(v.imputed)}")

    comp = [v for v in ranking.verdicts if v.status == COMPATIBLE]
    check = [v for v in ranking.verdicts if v.status == NEEDS_CHECK]
    print(f"СОВМЕСТИМЫЕ АНАЛОГИ ({len(comp)}): все критичные ТТХ известны и подходят")
    for v in comp:
        show(v)
    print()
    print(f"ТРЕБУЮТ ПРОВЕРКИ ({len(check)}): нарушений нет, но часть критичных ТТХ неизвестна")
    for v in check:
        show(v)
    if ranking.excluded_no_offer:
        print()
        print("БЕЗ ДОСТУПНОГО ПРЕДЛОЖЕНИЯ: " + ", ".join(v.item.title for v in ranking.excluded_no_offer))
    print()
    print(f"НЕСОВМЕСТИМЫ ({len(incompatible)}):")
    for v in incompatible:
        reasons = "; ".join(c.message for c in v.problems if c.status != OK)
        print(f"  × {v.item.brand} — {v.item.title}: {reasons}")
    print()
    print("Веса: " + ", ".join(f"{c.code}={c.weight:.3f}" for c in ranking.criteria))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
