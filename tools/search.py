"""Поиск по каталогу в разных режимах — для проверки и демонстрации.

    python -X utf8 tools/search.py "диск для записи с камер 2 ТБ"
    python -X utf8 tools/search.py "TL-SG1008P" --modes bm25 dense hybrid
    python -X utf8 tools/search.py "чем запитать камеры" --no-expand
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.db import connect  # noqa: E402
from searchfast.search import SearchEngine  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("queries", nargs="+")
    ap.add_argument("--modes", nargs="+", default=["bm25", "dense", "hybrid", "hybrid_rerank"])
    ap.add_argument("-k", type=int, default=5)
    ap.add_argument("--no-expand", action="store_true", help="отключить словарь понятий")
    ap.add_argument("--no-structured", action="store_true", help="отключить канал ТТХ")
    args = ap.parse_args()
    with connect() as conn:
        eng = SearchEngine(conn)
        info = eng.build()
        print(f"Индекс: документов {info['documents']}, новых эмбеддингов {info['embeddings_new']} "
              f"({info['embeddings_ms']:.0f} мс), BM25 {info['bm25_ms']:.0f} мс\n")
        for q in args.queries:
            for mode in args.modes:
                r = eng.search(q, mode, k=args.k, expand=not args.no_expand, structured=not args.no_structured)
                exp = f"  [+{'; '.join(r.expansions)}]" if r.expansions else ""
                if r.category and mode.startswith("hybrid"):
                    exp += f"  {{{r.category}: {r.constraints}}}"
                times = ", ".join(f"{k} {v:.0f}" for k, v in r.timings_ms.items() if k != "total")
                print(f"«{q}» — {mode}: {r.timings_ms['total']:.0f} мс ({times}){exp}")
                for i, h in enumerate(r.hits, 1):
                    mark = " [артикул]" if h.exact_sku else ""
                    print(f"   {i}. {h.title[:95]}{mark}")
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
