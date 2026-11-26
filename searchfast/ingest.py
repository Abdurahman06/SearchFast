"""Загрузка прайсов поставщиков (CSV/JSON) в единый формат Item.

У каждого поставщика свои названия колонок, разделитель и кодировка — они
задаются конфигурацией, а не кодом (в БД — supplier.feed_config).
XLSX подключается позже через openpyxl тем же интерфейсом.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

from .analogs import Item, Offer
from .extract_rules import as_dict, extract
from .text import clean_text, mpn_norm, parse_number

FIELDS = ("sku", "title", "description", "brand", "mpn", "price", "stock", "warranty_months",
          "lead_time_days", "category", "checked_at", "url")


@dataclass
class FeedConfig:
    supplier: str
    path: str
    format: str = "csv"                              # csv / json
    columns: dict[str, str] = field(default_factory=dict)   # наше поле → колонка поставщика
    delimiter: str = ";"
    encoding: str = "utf-8-sig"
    category_map: dict[str, str] = field(default_factory=dict)  # категория поставщика → наша
    default_category: str | None = None
    classify: bool = False            # категорию определять по названию (searchfast.classify)

    @classmethod
    def from_dict(cls, d: dict, base_dir: Path | None = None) -> "FeedConfig":
        cfg = cls(**d)
        if base_dir is not None and not Path(cfg.path).is_absolute():
            cfg.path = str(base_dir / cfg.path)
        unknown = set(cfg.columns) - set(FIELDS)
        if unknown:
            raise ValueError(f"{cfg.supplier}: неизвестные поля маппинга {sorted(unknown)}")
        for required in ("sku", "title", "price"):
            if required not in cfg.columns:
                raise ValueError(f"{cfg.supplier}: в маппинге нет обязательного поля {required}")
        return cfg


@dataclass
class RawRow:
    supplier: str
    data: dict[str, str]                             # наши поля
    payload: dict[str, str]                          # исходная строка целиком
    content_hash: str


def _hash(payload: dict) -> str:
    norm = json.dumps({k: " ".join(str(v).split()) for k, v in sorted(payload.items())}, ensure_ascii=False)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def read_feed(cfg: FeedConfig) -> Iterator[RawRow]:
    path = Path(cfg.path)
    if cfg.format == "csv":
        with path.open(encoding=cfg.encoding, newline="") as f:
            records: Iterable[dict] = list(csv.DictReader(f, delimiter=cfg.delimiter))
    elif cfg.format == "json":
        records = json.loads(path.read_text(encoding=cfg.encoding))
    else:
        raise ValueError(f"формат {cfg.format} не поддерживается")
    for rec in records:
        payload = {str(k): "" if v is None else str(v) for k, v in rec.items()}
        data = {ours: payload.get(theirs, "").strip() for ours, theirs in cfg.columns.items()}
        if not data.get("sku") or not data.get("title"):
            continue
        yield RawRow(cfg.supplier, data, payload, _hash(payload))


def category_of(row: RawRow, cfg: FeedConfig) -> str | None:
    d = row.data
    if cfg.classify:
        from .classify import classify
        return classify(d.get("title", ""), d.get("description", ""))
    return cfg.category_map.get(d.get("category", ""), cfg.default_category)


def parse_checked_at(s: str | None) -> datetime | None:
    """Дата проверки цены из источника (ISO 8601). Без неё — время загрузки."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_price(s: str) -> float | None:
    s = re.sub(r"[^\d,.\s]", "", s or "").strip()
    if not s:
        return None
    s = s.replace(" ", "").replace(" ", "")
    if s.count(",") == 1 and s.count(".") == 0:
        s = s.replace(",", ".")
    s = s.replace(",", "")
    try:
        return parse_number(s)
    except ValueError:
        return None


def parse_stock(s: str) -> tuple[str, int | None]:
    """'в наличии' / '>10' / '5' / '0' / 'под заказ' → (статус, количество или None)."""
    t = (s or "").strip().lower()
    if not t:
        return "unknown", None
    if re.fullmatch(r"\d+", t):
        n = int(t)
        return ("out_of_stock" if n == 0 else "low" if n < 3 else "in_stock"), n
    if re.match(r"[>≥]\s*\d+|много|есть|в наличии|да|in stock", t):
        return "in_stock", None
    if "заказ" in t or "order" in t or "ожида" in t or "preorder" in t:
        return "on_order", None
    if re.match(r"нет|0|out", t):
        return "out_of_stock", 0
    return "unknown", None


def _int_or_none(s: str | None) -> int | None:
    m = re.search(r"\d+", s or "")
    return int(m.group(0)) if m else None


def to_item(row: RawRow, cfg: FeedConfig, brand_tiers: dict[str, str] | None = None,
            checked_at: datetime | None = None) -> Item | None:
    """Строка прайса → Item с извлечёнными ТТХ. None, если категорию не определить."""
    d = row.data
    cat = category_of(row, cfg)
    if cat is None:
        return None
    text = clean_text(" ".join(x for x in (d.get("title"), d.get("description")) if x))
    attrs = as_dict(extract(text, cat))
    price = parse_price(d.get("price", ""))
    offers = []
    if price:
        status, _qty = parse_stock(d.get("stock", ""))
        offers.append(Offer(cfg.supplier, price, stock_status=status,
                            warranty_months=_int_or_none(d.get("warranty_months")),
                            lead_time_days=_int_or_none(d.get("lead_time_days")),
                            checked_at=parse_checked_at(d.get("checked_at")) or checked_at
                            or datetime.now(timezone.utc),
                            url=d.get("url") or None))
    brand = d.get("brand") or None
    tier = (brand_tiers or {}).get((brand or "").lower())
    return Item(id=f"{cfg.supplier}:{d['sku']}", category=cat, title=d["title"], attrs=attrs,
                brand=brand, brand_tier=tier, offers=offers)


def load_feeds(config_path: str | Path, checked_at: datetime | None = None) -> tuple[list[Item], dict[str, str]]:
    """Читает конфиг {"feeds":[...], "brand_tiers":{...}} и все прайсы.
    Возвращает (позиции, словарь id позиции → нормализованный артикул производителя)."""
    config_path = Path(config_path)
    conf = json.loads(config_path.read_text(encoding="utf-8"))
    tiers = {k.lower(): v for k, v in conf.get("brand_tiers", {}).items()}
    items: list[Item] = []
    mpns: dict[str, str] = {}
    for fd in conf["feeds"]:
        cfg = FeedConfig.from_dict(fd, config_path.parent)
        for row in read_feed(cfg):
            item = to_item(row, cfg, tiers, checked_at)
            if item is None:
                continue
            items.append(item)
            mpns[item.id] = mpn_norm(row.data.get("mpn") or row.data.get("sku"))
    return items, mpns


@dataclass
class MergeReport:
    groups: int
    merged_items: int                                  # сколько позиций слились с другими
    conflicts: dict[str, list[str]]                    # id товара → атрибуты с расхождением


def merge_by_mpn(items: list[Item], mpns: dict[str, str]) -> tuple[list[Item], MergeReport]:
    """Первая версия сопоставления (E5) и слияния (E6): позиции с одинаковыми
    брендом и нормализованным артикулом производителя → один товар.
    Совпадающие ТТХ объединяются; при расхождении атрибут становится
    неизвестным и попадает в отчёт о конфликтах (не выбираем наугад)."""
    groups: dict[tuple[str, str, str], list[Item]] = {}
    for it in items:
        key = (it.category, (it.brand or "").lower(), mpns.get(it.id, ""))
        if not key[2]:
            key = (it.category, "", it.id)             # без артикула не сливаем
        groups.setdefault(key, []).append(it)

    out: list[Item] = []
    conflicts: dict[str, list[str]] = {}
    merged = 0
    for (_, _, mpn), group in groups.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        merged += len(group)
        base = group[0]
        attrs: dict = {}
        bad: list[str] = []
        for code in sorted({c for g in group for c in g.attrs}):
            values = {repr(g.attrs[code]) for g in group if code in g.attrs}
            if len(values) == 1:
                attrs[code] = next(g.attrs[code] for g in group if code in g.attrs)
            else:
                bad.append(code)
        pid = f"mpn:{mpn}"
        if bad:
            conflicts[pid] = bad
        out.append(Item(pid, base.category, base.title, attrs, base.brand, base.brand_tier,
                        [o for g in group for o in g.offers]))
    return out, MergeReport(len(groups), merged, conflicts)
