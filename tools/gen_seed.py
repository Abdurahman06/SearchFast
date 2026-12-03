"""Генерирует design/seed.sql из searchfast/dictionary.py.

    python -X utf8 tools/gen_seed.py > design/seed.sql
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.dictionary import ATTRIBUTES, CATEGORIES, UNITS, validate_dictionary  # noqa: E402


def q(v) -> str:
    """SQL-литерал."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def arr(values) -> str:
    if not values:
        return "'{}'::text[]"
    return "ARRAY[" + ", ".join(q(v) for v in values) + "]::text[]"


def js(v) -> str:
    return "NULL" if v is None else q(json.dumps(v, ensure_ascii=False)) + "::jsonb"


def values_block(rows: list[str]) -> str:
    return ",\n".join("    " + r for r in rows)


def main() -> int:
    errors = validate_dictionary()
    if errors:
        print("Словарь содержит ошибки:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 1

    out: list[str] = [
        "-- =====================================================================",
        "-- SearchFast v2 — справочники. ФАЙЛ СГЕНЕРИРОВАН tools/gen_seed.py",
        "-- из searchfast/dictionary.py — правьте словарь, а не этот файл.",
        "-- Идемпотентен: применяется и к новой базе, и к работающей (новые категории без потери товаров).",
        "-- =====================================================================",
        "",
        "BEGIN;",
        "",
        "INSERT INTO unit (code, name_ru, dimension, to_base, is_base, aliases) VALUES",
        values_block([f"({q(u.code)}, {q(u.name_ru)}, {q(u.dimension)}, {q(float(u.to_base))}, {q(u.is_base)}, "
                      f"{arr(u.aliases)})" for u in UNITS]),
        "ON CONFLICT (code) DO UPDATE SET name_ru = EXCLUDED.name_ru, dimension = EXCLUDED.dimension,",
        "    to_base = EXCLUDED.to_base, is_base = EXCLUDED.is_base, aliases = EXCLUDED.aliases;",
        "",
    ]

    roots = [c for c in CATEGORIES if c.parent is None]
    leaves = [c for c in CATEGORIES if c.parent is not None]
    out += [
        "INSERT INTO category (code, name_ru) VALUES",
        values_block([f"({q(c.code)}, {q(c.name_ru)})" for c in roots]),
        "ON CONFLICT (code) DO UPDATE SET name_ru = EXCLUDED.name_ru;",
        "",
        "INSERT INTO category (parent_id, code, name_ru)",
        "SELECT p.id, v.code, v.name_ru FROM (VALUES",
        values_block([f"({q(c.parent)}, {q(c.code)}, {q(c.name_ru)})" for c in leaves]),
        ") AS v(parent, code, name_ru)",
        "JOIN category p ON p.code = v.parent",
        "ON CONFLICT (code) DO UPDATE SET parent_id = EXCLUDED.parent_id, name_ru = EXCLUDED.name_ru;",
        "",
        "INSERT INTO attribute (code, name_ru, data_type, dimension, display_unit, is_multi, min_value, max_value, "
        "description) VALUES",
        values_block([f"({q(a.code)}, {q(a.name_ru)}, {q(a.data_type)}, {q(a.dimension)}, {q(a.display_unit)}, "
                      f"{q(a.is_multi)}, {q(a.min_value)}, {q(a.max_value)}, {q(a.description)})"
                      for a in ATTRIBUTES]),
        "ON CONFLICT (code) DO UPDATE SET name_ru = EXCLUDED.name_ru, data_type = EXCLUDED.data_type,",
        "    dimension = EXCLUDED.dimension, display_unit = EXCLUDED.display_unit, is_multi = EXCLUDED.is_multi,",
        "    min_value = EXCLUDED.min_value, max_value = EXCLUDED.max_value, description = EXCLUDED.description;",
        "",
    ]

    enum_rows = [f"({q(a.code)}, {q(v.code)}, {q(v.label_ru)}, {arr(v.synonyms)}, {q(v.ord)}::int)"
                 for a in ATTRIBUTES for v in a.values]
    out += [
        "INSERT INTO attribute_enum_value (attribute_id, code, label_ru, synonyms, ord)",
        "SELECT a.id, v.code, v.label_ru, v.synonyms, v.ord FROM (VALUES",
        values_block(enum_rows),
        ") AS v(attr, code, label_ru, synonyms, ord)",
        "JOIN attribute a ON a.code = v.attr",
        "ON CONFLICT (attribute_id, code) DO UPDATE SET label_ru = EXCLUDED.label_ru, synonyms = EXCLUDED.synonyms,",
        "    ord = EXCLUDED.ord;",
        "",
    ]

    ca_rows = []
    for c in leaves:
        for ca in c.attributes:
            cond = None if ca.applies_if is None else {"attribute": ca.applies_if[0], "value": ca.applies_if[1]}
            ca_rows.append(
                f"({q(c.code)}, {q(ca.attribute)}, {q(ca.required)}, {q(ca.criterion)}, "
                f"{q(ca.weight)}::numeric, {q(ca.critical)}, {q(ca.compat)}, {js(cond)}, {js(ca.absent_means)})")
    out += [
        "INSERT INTO category_attribute (category_id, attribute_id, is_required, criterion, default_weight,",
        "                                is_critical, compat_rule, applies_if, absent_means)",
        "SELECT c.id, a.id, v.req, v.crit, v.w, v.critical, v.compat, v.applies_if, v.absent_means FROM (VALUES",
        values_block(ca_rows),
        ") AS v(cat, attr, req, crit, w, critical, compat, applies_if, absent_means)",
        "JOIN category  c ON c.code = v.cat",
        "JOIN attribute a ON a.code = v.attr",
        "ON CONFLICT (category_id, attribute_id) DO UPDATE SET is_required = EXCLUDED.is_required,",
        "    criterion = EXCLUDED.criterion, default_weight = EXCLUDED.default_weight, is_critical = EXCLUDED.is_critical,",
        "    compat_rule = EXCLUDED.compat_rule, applies_if = EXCLUDED.applies_if, absent_means = EXCLUDED.absent_means;",
        "",
        "COMMIT;",
        "",
    ]
    sys.stdout.write("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
