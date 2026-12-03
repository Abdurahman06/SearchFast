"""Слой PostgreSQL: подключение, инициализация схемы, синхронизация прайсов,
чтение каталога для подбора аналогов.

Подключение: переменная окружения DATABASE_URL, а если её нет — встроенный
PostgreSQL (пакет pgserver) с данными в data/pg. Встроенный сервер работает
на Linux, Windows и macOS без установщика и Docker.

Синхронизация прайса (sync_feed) — ответ на вопрос «как данные остаются актуальными»:
  * каждая загрузка — партия import_batch; одинаковый файл повторно не разбирается,
    но подтверждает цены (checked_at);
  * изменилась строка (content_hash) → ТТХ извлекаются заново;
  * изменилась цена или наличие → запись в offer_history;
  * позиция пропала из прайса → предложение снимается (is_active=false) с записью
    в историю; защита: если в файле < 50 % прошлых позиций, снятие не выполняется;
  * поставщик перестал присылать прайс → цены стареют и через FRESH_DAYS дней
    исключаются из подбора (analogs.best_offer).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .analogs import Item, Offer
from .dictionary import attribute
from .extract_rules import extract
from .ingest import (FeedConfig, RawRow, _int_or_none, category_of, parse_checked_at, parse_price, parse_stock,
                     read_feed)
from .text import clean_text, mpn_norm

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "design" / "schema.sql"
SEED = ROOT / "design" / "seed.sql"
DEFAULT_DB = "searchfast"
MIN_SHARE_FOR_REMOVAL = 0.5

_server = None


def server_uri(datadir: str | Path | None = None) -> str:
    """URI встроенного PostgreSQL (запускается при первом обращении)."""
    global _server
    if _server is None:
        import pgserver   # импорт здесь: при DATABASE_URL пакет не нужен
        _server = pgserver.get_server(str(datadir or ROOT / "data" / "pg"), cleanup_mode=None)
    return _server.get_uri()


def database_url(dbname: str = DEFAULT_DB) -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    base = server_uri()
    with psycopg.connect(base, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone():
            c.execute(f'CREATE DATABASE "{dbname}"')
    return base.replace("/postgres?", f"/{dbname}?")


def connect(dbname: str = DEFAULT_DB) -> psycopg.Connection:
    return psycopg.connect(database_url(dbname))


def init_db(conn: psycopg.Connection, reset: bool = False) -> bool:
    """Создаёт схему и справочники, если их нет. Возвращает True, если создавала."""
    if reset:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    exists = conn.execute("SELECT to_regclass('public.supplier')").fetchone()[0]
    if exists:
        sync_dictionary(conn)          # новые категории и характеристики словаря — в работающую базу
        return False
    conn.execute(SCHEMA.read_text(encoding="utf-8"))
    conn.execute(SEED.read_text(encoding="utf-8").replace("BEGIN;", "").replace("COMMIT;", ""))
    conn.commit()
    return True


def sync_dictionary(conn: psycopg.Connection) -> None:
    """Применяет design/seed.sql (вставка или обновление) — справочники совпадают со словарём."""
    conn.execute(SEED.read_text(encoding="utf-8").replace("BEGIN;", "").replace("COMMIT;", ""))
    conn.commit()


# ------------------------------------------------------------------ справочники

def _ids(conn, table: str) -> dict[str, int]:
    return {code: id_ for id_, code in conn.execute(f"SELECT id, code FROM {table}").fetchall()}


def brand_name(name: str | None) -> str | None:
    """«Western Digital (WD)» → «Western Digital»; «TOSHIBA» и «Toshiba» сравниваются без регистра."""
    if not name:
        return None
    name = re.sub(r"\s*\(.*?\)", "", name).strip()
    return name or None


def _brand_id(conn, name: str | None, tiers: dict[str, str], tier_source: str) -> int | None:
    name = brand_name(name)
    if not name:
        return None
    row = conn.execute("SELECT id FROM brand WHERE lower(name) = lower(%s) OR lower(%s) = ANY("
                       "SELECT lower(a) FROM unnest(aliases) a)", (name, name)).fetchone()
    tier = tiers.get(name.lower())
    if row:
        if tier:
            conn.execute("UPDATE brand SET tier = %s, tier_source = %s WHERE id = %s", (tier, tier_source, row[0]))
        return row[0]
    return conn.execute("INSERT INTO brand (name, tier, tier_source) VALUES (%s, %s, %s) RETURNING id",
                        (name, tier, tier_source if tier else None)).fetchone()[0]


# ------------------------------------------------------------------ синхронизация

@dataclass
class SyncReport:
    supplier: str
    batch_id: int
    status: str
    rows_total: int = 0
    rows_new: int = 0
    rows_changed: int = 0
    rows_unchanged: int = 0
    rows_failed: int = 0
    rows_removed: int = 0
    removed_skus: list[str] = field(default_factory=list)
    price_changes: list[tuple[str, float | None, float]] = field(default_factory=list)
    stock_changes: list[tuple[str, str | None, str]] = field(default_factory=list)
    warning: str | None = None


def _file_sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _attr_columns(code: str, value: Any) -> list[tuple]:
    """Значение атрибута → строки (value_num, value_bool, value_enum, value_text)."""
    a = attribute(code)
    if a.data_type in ("number", "integer"):
        return [(float(value), None, None, None)]
    if a.data_type == "boolean":
        return [(None, bool(value), None, None)]
    if a.data_type == "enum":
        codes = value if isinstance(value, tuple) else (value,)
        return [(None, None, c, None) for c in codes]
    return [(None, None, None, str(value))]


def sync_feed(conn: psycopg.Connection, cfg: FeedConfig, brand_tiers: dict[str, str] | None = None,
              now: datetime | None = None, tier_source: str = "экспертная оценка (feeds.json)") -> SyncReport:
    now = now or datetime.now(timezone.utc)
    tiers = {k.lower(): v for k, v in (brand_tiers or {}).items()}
    cats = _ids(conn, "category")
    attrs = _ids(conn, "attribute")

    sup_id = conn.execute(
        """INSERT INTO supplier (code, name, kind, feed_type, feed_config)
           VALUES (%s, %s, 'wholesale', %s, %s)
           ON CONFLICT (code) DO UPDATE SET feed_config = EXCLUDED.feed_config, feed_type = EXCLUDED.feed_type
           RETURNING id""",
        (cfg.supplier, cfg.supplier, cfg.format, Jsonb(cfg.__dict__))).fetchone()[0]

    sha = _file_sha(cfg.path)
    last = conn.execute("SELECT file_sha256 FROM import_batch WHERE supplier_id = %s AND status = 'done' "
                        "ORDER BY id DESC LIMIT 1", (sup_id,)).fetchone()
    if last and last[0] == sha:
        batch_id = conn.execute(
            "INSERT INTO import_batch (supplier_id, source_uri, file_sha256, status, finished_at) "
            "VALUES (%s, %s, %s, 'skipped', %s) RETURNING id", (sup_id, cfg.path, sha, now)).fetchone()[0]
        # файл тот же — цены и наличие подтверждены на текущий момент
        conn.execute("UPDATE offer o SET checked_at = %s FROM supplier_item si "
                     "WHERE o.supplier_item_id = si.id AND si.supplier_id = %s AND o.is_active", (now, sup_id))
        conn.commit()
        return SyncReport(cfg.supplier, batch_id, "skipped")

    batch_id = conn.execute("INSERT INTO import_batch (supplier_id, source_uri, file_sha256, started_at) "
                            "VALUES (%s, %s, %s, %s) RETURNING id", (sup_id, cfg.path, sha, now)).fetchone()[0]
    rep = SyncReport(cfg.supplier, batch_id, "done")
    prev_active = len(_active_item_ids(conn, sup_id))
    run_id: int | None = None
    seen_items: list[int] = []
    touched_products: set[int] = set()

    for row in read_feed(cfg):
        rep.rows_total += 1
        try:
            item_id, changed, is_new, product_id = _upsert_item(conn, row, cfg, sup_id, batch_id, cats, tiers,
                                                                tier_source, now)
        except (ValueError, KeyError):            # строка с ошибкой не роняет всю загрузку
            rep.rows_failed += 1
            continue
        seen_items.append(item_id)
        if is_new:
            rep.rows_new += 1
        elif changed:
            rep.rows_changed += 1
        else:
            rep.rows_unchanged += 1
        if changed or is_new:
            if run_id is None:
                run_id = conn.execute("INSERT INTO extraction_run (method, started_at) VALUES ('rules', %s) "
                                      "RETURNING id", (now,)).fetchone()[0]
            _store_extractions(conn, run_id, item_id, row, cfg, attrs)
            if product_id:
                touched_products.add(product_id)
        _upsert_offer(conn, item_id, row, now, rep)

    # позиции, пропавшие из прайса
    missing = len(set(_active_item_ids(conn, sup_id)) - set(seen_items))
    if missing > 0 and rep.rows_total < MIN_SHARE_FOR_REMOVAL * prev_active:
        rep.warning = (f"в файле {rep.rows_total} строк при {prev_active} активных предложениях — "
                       f"похоже на неполный прайс, снятие {missing} позиций не выполнено")
    elif missing > 0:
        removed = conn.execute(
            """UPDATE offer o SET is_active = false
               FROM supplier_item si
               WHERE o.supplier_item_id = si.id AND si.supplier_id = %s AND o.is_active
                 AND NOT (si.id = ANY(%s))
               RETURNING o.id, si.supplier_sku""", (sup_id, seen_items)).fetchall()
        rep.removed_skus = sorted(sku for _, sku in removed)
        for oid, _ in removed:
            conn.execute("INSERT INTO offer_history (offer_id, price, stock_status, recorded_at) "
                         "SELECT id, price, 'removed_from_feed', %s FROM offer WHERE id = %s", (now, oid))
        rep.rows_removed = len(removed)

    if touched_products:
        rebuild_product_attributes(conn, touched_products)
    if run_id is not None:
        conn.execute("UPDATE extraction_run SET finished_at = %s, items_total = %s WHERE id = %s",
                     (datetime.now(timezone.utc), rep.rows_new + rep.rows_changed, run_id))
    conn.execute(
        """UPDATE import_batch SET status = 'done', finished_at = %s, rows_total = %s, rows_new = %s,
           rows_changed = %s, rows_unchanged = %s, rows_failed = %s, rows_removed = %s, warning = %s
           WHERE id = %s""",
        (datetime.now(timezone.utc), rep.rows_total, rep.rows_new, rep.rows_changed, rep.rows_unchanged,
         rep.rows_failed, rep.rows_removed, rep.warning, batch_id))
    conn.commit()
    return rep


def _active_item_ids(conn, sup_id: int) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT si.id FROM supplier_item si JOIN offer o ON o.supplier_item_id = si.id "
        "WHERE si.supplier_id = %s AND o.is_active", (sup_id,)).fetchall()]


def _upsert_item(conn, row: RawRow, cfg: FeedConfig, sup_id: int, batch_id: int, cats: dict[str, int],
                 tiers: dict[str, str], tier_source: str, now: datetime) -> tuple[int, bool, bool, int | None]:
    d = row.data
    cat_code = category_of(row, cfg)
    cat_id = cats.get(cat_code) if cat_code else None
    raw_id = conn.execute(
        """INSERT INTO raw_item (batch_id, supplier_id, supplier_sku, payload, content_hash)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (supplier_id, supplier_sku, content_hash) DO UPDATE SET batch_id = raw_item.batch_id
           RETURNING id""",
        (batch_id, sup_id, d["sku"], Jsonb(row.payload), row.content_hash)).fetchone()[0]

    cur = conn.execute("SELECT id, content_hash, product_id FROM supplier_item WHERE supplier_id = %s "
                       "AND supplier_sku = %s", (sup_id, d["sku"])).fetchone()
    brand_id = _brand_id(conn, d.get("brand"), tiers, tier_source)
    if cur and cur[1] == row.content_hash:
        conn.execute("UPDATE supplier_item SET last_seen = %s WHERE id = %s", (now, cur[0]))
        return cur[0], False, False, cur[2]

    title = clean_text(d["title"])
    desc = clean_text(d.get("description")) or None
    mpn = d.get("mpn") or None
    product_id = cur[2] if cur else None
    method, status = None, "pending"
    if cat_id is not None and product_id is None:
        norm = mpn_norm(mpn) if mpn else None
        if norm and brand_id:
            found = conn.execute("SELECT id FROM product WHERE brand_id = %s AND mpn_norm = %s",
                                 (brand_id, norm)).fetchone()
            if found:
                product_id, method, status = found[0], "mpn", "matched"
        if product_id is None:
            product_id = conn.execute(
                "INSERT INTO product (category_id, brand_id, mpn, mpn_norm, canonical_title) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (cat_id, brand_id, mpn, norm, title)).fetchone()[0]
            status = "new_product"
    if cur:
        conn.execute(
            """UPDATE supplier_item SET last_raw_item_id = %s, content_hash = %s, title = %s, description = %s,
               brand_raw = %s, mpn_raw = %s, supplier_category = %s, category_id = %s, last_seen = %s,
               product_id = %s WHERE id = %s""",
            (raw_id, row.content_hash, title, desc, d.get("brand"), mpn, d.get("category"), cat_id, now,
             product_id, cur[0]))
        return cur[0], True, False, product_id
    item_id = conn.execute(
        """INSERT INTO supplier_item (supplier_id, supplier_sku, last_raw_item_id, content_hash, title,
           description, brand_raw, mpn_raw, supplier_category, category_id, category_method, product_id,
           match_method, match_status, first_seen, last_seen)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (sup_id, d["sku"], raw_id, row.content_hash, title, desc, d.get("brand"), mpn, d.get("category"),
         cat_id, ("rules" if cfg.classify else "mapping") if cat_id else None, product_id, method, status,
         now, now)).fetchone()[0]
    return item_id, True, True, product_id


def _store_extractions(conn, run_id: int, item_id: int, row: RawRow, cfg: FeedConfig, attrs: dict[str, int]) -> None:
    cat_code = category_of(row, cfg)
    if not cat_code:
        return
    text = clean_text(" ".join(x for x in (row.data.get("title"), row.data.get("description")) if x))
    for e in extract(text, cat_code):
        for num, b, enum, txt in _attr_columns(e.code, e.value):
            conn.execute(
                """INSERT INTO attribute_extraction (run_id, supplier_item_id, content_hash, attribute_id,
                   value_num, value_bool, value_enum, value_text, value_raw, unit_raw, evidence,
                   span_start, span_end, confidence)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (run_id, item_id, row.content_hash, attrs[e.code], num, b, enum, txt, e.value_raw, e.unit_raw,
                 e.evidence, e.start, e.end, e.confidence))


def _upsert_offer(conn, item_id: int, row: RawRow, now: datetime, rep: SyncReport) -> None:
    d = row.data
    price = parse_price(d.get("price", ""))
    if not price:
        return
    status, qty = parse_stock(d.get("stock", ""))
    warranty = _int_or_none(d.get("warranty_months"))
    lead = _int_or_none(d.get("lead_time_days"))
    checked = parse_checked_at(d.get("checked_at")) or now
    url = d.get("url") or None
    cur = conn.execute("SELECT id, price, stock_status, stock_qty, is_active FROM offer WHERE supplier_item_id = %s",
                       (item_id,)).fetchone()
    if cur is None:
        oid = conn.execute(
            """INSERT INTO offer (supplier_item_id, price, stock_status, stock_qty, warranty_months,
               lead_time_days, checked_at, url) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (item_id, price, status, qty, warranty, lead, checked, url)).fetchone()[0]
        changed = True
    else:
        oid, old_price, old_status, old_qty, was_active = cur
        changed = float(old_price) != price or old_status != status or old_qty != qty or not was_active
        if float(old_price) != price:
            rep.price_changes.append((d["sku"], float(old_price), price))
        if old_status != status or not was_active:
            rep.stock_changes.append((d["sku"], old_status if was_active else "removed_from_feed", status))
        conn.execute(
            """UPDATE offer SET price = %s, stock_status = %s, stock_qty = %s, warranty_months = %s,
               lead_time_days = %s, checked_at = %s, url = %s, is_active = true WHERE id = %s""",
            (price, status, qty, warranty, lead, checked, url, oid))
    if changed:
        conn.execute("INSERT INTO offer_history (offer_id, price, stock_status, stock_qty, recorded_at) "
                     "VALUES (%s, %s, %s, %s, %s)", (oid, price, status, qty, now))


def rebuild_product_attributes(conn, product_ids: set[int] | list[int]) -> None:
    """Слияние ТТХ товара по всем его позициям поставщиков (этап E6, первая версия):
    совпадающие значения подтверждаются (sources_count), расхождения помечаются
    has_conflict и в подбор не идут."""
    rows = conn.execute(
        """SELECT si.product_id, si.id, a.code, ae.value_num, ae.value_bool, ae.value_enum, ae.value_text,
                  ae.confidence, ae.id
           FROM supplier_item si
           JOIN attribute_extraction ae ON ae.supplier_item_id = si.id AND ae.content_hash = si.content_hash
           JOIN attribute a ON a.id = ae.attribute_id
           WHERE si.product_id = ANY(%s) AND ae.validation = 'ok'
             AND ae.run_id = (SELECT max(run_id) FROM attribute_extraction x
                              WHERE x.supplier_item_id = si.id AND x.content_hash = si.content_hash)""",
        (list(product_ids),)).fetchall()
    # product → attr → item → значение (для множеств — frozenset кодов)
    data: dict[int, dict[str, dict[int, Any]]] = {}
    best: dict[tuple[int, str], tuple[float, int]] = {}
    for pid, iid, code, num, b, enum, txt, conf, eid in rows:
        a = attribute(code)
        slot = data.setdefault(pid, {}).setdefault(code, {})
        if a.is_multi:
            slot[iid] = frozenset(slot.get(iid, frozenset()) | {enum})
        else:
            slot[iid] = float(num) if num is not None else b if b is not None else enum if enum is not None else txt
        if (pid, code) not in best or (conf or 0) > best[(pid, code)][0]:
            best[(pid, code)] = (conf or 0, eid)

    attr_ids = _ids(conn, "attribute")
    conn.execute("DELETE FROM product_attribute WHERE product_id = ANY(%s) AND NOT is_verified", (list(product_ids),))
    for pid, by_attr in data.items():
        for code, by_item in by_attr.items():
            values = set(by_item.values())
            conflict = len(values) > 1
            if conflict:
                conn.execute("INSERT INTO product_attribute (product_id, attribute_id, has_conflict, sources_count) "
                             "VALUES (%s, %s, true, %s) ON CONFLICT DO NOTHING", (pid, attr_ids[code], len(by_item)))
                continue
            value = next(iter(values))
            if isinstance(value, frozenset):
                value = tuple(sorted(value))
            for num, b, enum, txt in _attr_columns(code, value):
                conn.execute(
                    """INSERT INTO product_attribute (product_id, attribute_id, value_num, value_bool, value_enum,
                       value_text, confidence, sources_count, best_extraction_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    (pid, attr_ids[code], num, b, enum, txt, best[(pid, code)][0], len(by_item),
                     best[(pid, code)][1]))


def reextract(conn, category_codes: list[str] | None = None) -> tuple[int, int]:
    """Заново извлекает ТТХ уже загруженных позиций текущими правилами (после их улучшения),
    не трогая цены. Возвращает (позиций, товаров)."""
    attrs = _ids(conn, "attribute")
    where, params = "", []
    if category_codes:
        where, params = "WHERE c.code = ANY(%s)", [category_codes]
    rows = conn.execute(f"""SELECT si.id, si.product_id, si.content_hash, c.code, si.title, si.description
                            FROM supplier_item si JOIN category c ON c.id = si.category_id {where}""", params).fetchall()
    run_id = conn.execute("INSERT INTO extraction_run (method, started_at, notes) VALUES ('rules', %s, %s) RETURNING id",
                          (datetime.now(timezone.utc), "повторное извлечение")).fetchone()[0]
    products = set()
    for iid, pid, chash, cat, title, desc in rows:
        text = clean_text(" ".join(x for x in (title, desc) if x))
        for e in extract(text, cat):
            for num, b, enum, txt in _attr_columns(e.code, e.value):
                conn.execute(
                    """INSERT INTO attribute_extraction (run_id, supplier_item_id, content_hash, attribute_id,
                       value_num, value_bool, value_enum, value_text, value_raw, unit_raw, evidence,
                       span_start, span_end, confidence)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (run_id, iid, chash, attrs[e.code], num, b, enum, txt, e.value_raw, e.unit_raw,
                     e.evidence, e.start, e.end, e.confidence))
        if pid:
            products.add(pid)
    conn.execute("UPDATE extraction_run SET finished_at = %s, items_total = %s WHERE id = %s",
                 (datetime.now(timezone.utc), len(rows), run_id))
    if products:
        rebuild_product_attributes(conn, products)
    conn.commit()
    return len(rows), len(products)


# ------------------------------------------------------------------ чтение для подбора

def load_items(conn, category_code: str | None = None) -> tuple[list[Item], dict[str, str]]:
    """Товары каталога как Item: ТТХ из product_attribute (без конфликтов),
    предложения — активные. Возвращает (товары, id → нормализованный артикул)."""
    where, params = "", []
    if category_code:
        where, params = "WHERE c.code = %s", [category_code]
    prods = conn.execute(
        f"""SELECT p.id, c.code, p.canonical_title, b.name, b.tier, p.mpn_norm
            FROM product p JOIN category c ON c.id = p.category_id LEFT JOIN brand b ON b.id = p.brand_id
            {where} ORDER BY p.id""", params).fetchall()
    ids = [r[0] for r in prods]
    attrs: dict[int, dict[str, Any]] = {i: {} for i in ids}
    for pid, code, num, b, enum, txt in conn.execute(
            """SELECT pa.product_id, a.code, pa.value_num, pa.value_bool, pa.value_enum, pa.value_text
               FROM product_attribute pa JOIN attribute a ON a.id = pa.attribute_id
               WHERE pa.product_id = ANY(%s) AND NOT pa.has_conflict""", (ids,)).fetchall():
        a = attribute(code)
        if a.is_multi:
            attrs[pid][code] = tuple(sorted(set(attrs[pid].get(code, ())) | {enum}))
        else:
            attrs[pid][code] = float(num) if num is not None else b if b is not None else enum if enum is not None else txt
    offers: dict[int, list[Offer]] = {i: [] for i in ids}
    for pid, sup, price, cur, st, lead, war, chk, url in conn.execute(
            """SELECT si.product_id, s.name, o.price, o.currency, o.stock_status, o.lead_time_days,
                      o.warranty_months, o.checked_at, o.url
               FROM offer o JOIN supplier_item si ON si.id = o.supplier_item_id JOIN supplier s ON s.id = si.supplier_id
               WHERE o.is_active AND si.product_id = ANY(%s)""", (ids,)).fetchall():
        offers[pid].append(Offer(sup, float(price), cur, st, lead, war, chk, url))
    items, mpns = [], {}
    for pid, cat, title, brand, tier, norm in prods:
        iid = f"p{pid}"
        items.append(Item(iid, cat, title, attrs[pid], brand, tier, offers[pid]))
        mpns[iid] = norm or ""
    return items, mpns


def load_feed_config(path: str | Path) -> tuple[list[FeedConfig], dict[str, str]]:
    path = Path(path)
    conf = json.loads(path.read_text(encoding="utf-8"))
    return [FeedConfig.from_dict(f, path.parent) for f in conf["feeds"]], conf.get("brand_tiers", {})
