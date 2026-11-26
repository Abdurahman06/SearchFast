"""Покрытие извлечения ТТХ по категориям: доля товаров, у которых атрибут определён.

Покрытие ≠ точность: точность считается по ручной разметке (extraction_gold).

    python -X utf8 tools/extraction_report.py
    python -X utf8 tools/extraction_report.py --missing storage.hdd capacity   # примеры, где не извлеклось
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.db import connect  # noqa: E402
from searchfast.dictionary import attribute, category  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--missing", nargs=2, metavar=("КАТЕГОРИЯ", "АТРИБУТ"))
    ap.add_argument("--limit", type=int, default=15)
    args = ap.parse_args()
    with connect() as conn:
        if args.missing:
            cat, code = args.missing
            rows = conn.execute(
                """SELECT p.canonical_title FROM product p JOIN category c ON c.id = p.category_id
                   WHERE c.code = %s AND NOT EXISTS (
                     SELECT 1 FROM product_attribute pa JOIN attribute a ON a.id = pa.attribute_id
                     WHERE pa.product_id = p.id AND a.code = %s AND NOT pa.has_conflict)
                   LIMIT %s""", (cat, code, args.limit)).fetchall()
            for (t,) in rows:
                print(" -", t)
            return 0

        totals = dict(conn.execute("""SELECT c.code, count(*) FROM product p JOIN category c ON c.id = p.category_id
                                      GROUP BY c.code""").fetchall())
        have = {(c, a): n for c, a, n in conn.execute(
            """SELECT c.code, a.code, count(DISTINCT pa.product_id) FROM product_attribute pa
               JOIN attribute a ON a.id = pa.attribute_id JOIN product p ON p.id = pa.product_id
               JOIN category c ON c.id = p.category_id WHERE NOT pa.has_conflict GROUP BY 1, 2""").fetchall()}
        conflicts = conn.execute("SELECT count(*) FROM product_attribute WHERE has_conflict").fetchone()[0]

        grand_req, grand_have = 0, 0
        for cat, total in sorted(totals.items()):
            print(f"\n{category(cat).name_ru} ({cat}) — товаров: {total}")
            for ca in category(cat).attributes:
                n = have.get((cat, ca.attribute), 0)
                mark = "*" if ca.required else " "
                bar = "█" * round(20 * n / total)
                print(f"  {mark} {attribute(ca.attribute).name_ru:32} {n:4}/{total:<4} {100 * n / total:5.1f}%  {bar}")
                if ca.required:
                    grand_req += total
                    grand_have += n
        print(f"\nОбязательные атрибуты (*): заполнено {grand_have} из {grand_req} "
              f"({100 * grand_have / max(grand_req, 1):.1f}%). Конфликтов между поставщиками: {conflicts}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
