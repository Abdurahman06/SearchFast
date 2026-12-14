"""Данные пользователей клиентских приложений: список сравнения, подписки, уведомления.

Уведомления формируются после каждой синхронизации прайсов (scan_subscriptions):
текущее лучшее предложение товара сравнивается с состоянием, запомненным при
последнем уведомлении. Бот забирает готовые тексты через API и отправляет их.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .analogs import Item, best_offer
from .db import load_items

SCHEMA_APP = Path(__file__).resolve().parent.parent / "design" / "schema_app.sql"
KINDS = ("price_drop", "in_stock", "any_change")
KIND_RU = {"price_drop": "снижение цены", "in_stock": "появление в наличии", "any_change": "любое изменение"}
AVAILABLE = ("in_stock", "low", "on_order")
STOCK_RU = {"in_stock": "в наличии", "low": "мало", "on_order": "под заказ", "out_of_stock": "нет в наличии",
            "unknown": "наличие не указано", None: "нет предложений"}


def ensure_schema(conn) -> None:
    conn.execute(SCHEMA_APP.read_text(encoding="utf-8"))
    conn.commit()


def upsert_user(conn, uid: int, first_name: str | None = None, username: str | None = None) -> None:
    conn.execute("""INSERT INTO app_user (id, first_name, username) VALUES (%s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET first_name = coalesce(EXCLUDED.first_name, app_user.first_name),
                    username = coalesce(EXCLUDED.username, app_user.username), seen_at = now()""",
                 (uid, first_name, username))


# ------------------------------------------------------------------ список сравнения

def compare_list(conn, uid: int) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT product_id FROM compare_item WHERE user_id = %s ORDER BY added_at", (uid,)).fetchall()]


def compare_add(conn, uid: int, pid: int) -> None:
    conn.execute("INSERT INTO compare_item (user_id, product_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (uid, pid))


def compare_remove(conn, uid: int, pid: int | None = None) -> None:
    if pid is None:
        conn.execute("DELETE FROM compare_item WHERE user_id = %s", (uid,))
    else:
        conn.execute("DELETE FROM compare_item WHERE user_id = %s AND product_id = %s", (uid, pid))


# ------------------------------------------------------------------ подписки

def _state(item: Item | None) -> tuple[float | None, str | None, str | None]:
    """(лучшая цена, наличие, поставщик) по свежим предложениям."""
    if item is None:
        return None, None, None
    o = best_offer(item)
    return (o.price, o.stock_status, o.supplier) if o else (None, None, None)


def subscribe(conn, uid: int, item: Item, kind: str, target_price: float | None = None) -> int:
    if kind not in KINDS:
        raise ValueError(f"kind: {' | '.join(KINDS)}")
    price, stock, _ = _state(item)
    return conn.execute(
        """INSERT INTO subscription (user_id, product_id, kind, target_price, last_price, last_stock)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (user_id, product_id, kind) DO UPDATE SET is_active = true,
               target_price = EXCLUDED.target_price, last_price = EXCLUDED.last_price, last_stock = EXCLUDED.last_stock
           RETURNING id""", (uid, int(item.id[1:]), kind, target_price, price, stock)).fetchone()[0]


def unsubscribe(conn, uid: int, sub_id: int) -> bool:
    return conn.execute("UPDATE subscription SET is_active = false WHERE id = %s AND user_id = %s",
                        (sub_id, uid)).rowcount > 0


def subscriptions(conn, uid: int) -> list[dict]:
    rows = conn.execute(
        """SELECT s.id, s.product_id, s.kind, s.target_price, s.last_price, s.last_stock, s.created_at
           FROM subscription s WHERE s.user_id = %s AND s.is_active ORDER BY s.created_at DESC""", (uid,)).fetchall()
    return [{"id": i, "product_id": p, "kind": k, "kind_ru": KIND_RU[k],
             "target_price": float(t) if t is not None else None,
             "last_price": float(lp) if lp is not None else None, "last_stock": ls, "created_at": c.isoformat()}
            for i, p, k, t, lp, ls, c in rows]


def _fmt(p: float) -> str:
    return f"{p:,.0f}".replace(",", " ") + " ₽"


def event_text(kind: str, title: str, old_price, old_stock, price, stock, supplier, target) -> str | None:
    """Текст уведомления или None, если событие не наступило."""
    was_avail, now_avail = old_stock in AVAILABLE, stock in AVAILABLE
    drop = price is not None and old_price is not None and price < old_price - 0.5
    if drop and target is not None and price > target:
        drop = False
    if kind in ("price_drop", "any_change") and drop:
        return f"📉 {title}\nЦена снизилась: {_fmt(old_price)} → {_fmt(price)} ({supplier})"
    if kind in ("in_stock", "any_change") and now_avail and not was_avail:
        p = f", {_fmt(price)}" if price is not None else ""
        return f"📦 {title}\nПоявился в наличии: {STOCK_RU.get(stock, stock)}{p} ({supplier})"
    if kind == "any_change" and was_avail and not now_avail:
        return f"⚠️ {title}\nБольше нет в наличии у поставщиков"
    if kind == "any_change" and price is not None and old_price is not None and price > old_price + 0.5:
        return f"📈 {title}\nЦена выросла: {_fmt(old_price)} → {_fmt(price)} ({supplier})"
    return None


def scan_subscriptions(conn, items: dict[int, Item] | None = None) -> int:
    """Сравнивает подписки с текущими ценами, создаёт уведомления. Возвращает их число."""
    subs = conn.execute("""SELECT id, user_id, product_id, kind, target_price, last_price, last_stock
                           FROM subscription WHERE is_active""").fetchall()
    if not subs:
        return 0
    if items is None:
        its, _ = load_items(conn)
        items = {int(i.id[1:]): i for i in its}
    created = 0
    for sid, uid, pid, kind, target, last_price, last_stock in subs:
        it = items.get(pid)
        price, stock, supplier = _state(it)
        old = float(last_price) if last_price is not None else None
        text = event_text(kind, f"{it.brand or ''} {it.title}".strip() if it else f"товар {pid}", old, last_stock,
                          price, stock, supplier, float(target) if target is not None else None)
        if text:
            conn.execute("INSERT INTO notification (subscription_id, user_id, product_id, text) "
                         "VALUES (%s, %s, %s, %s)", (sid, uid, pid, text))
            created += 1
        if (price, stock) != (old, last_stock):
            conn.execute("UPDATE subscription SET last_price = %s, last_stock = %s WHERE id = %s",
                         (price, stock, sid))
    conn.commit()
    return created


def pending_notifications(conn, limit: int = 50) -> list[dict]:
    rows = conn.execute("""SELECT id, user_id, product_id, text, payload FROM notification WHERE sent_at IS NULL
                           ORDER BY id LIMIT %s""", (limit,)).fetchall()
    return [{"id": i, "user_id": u, "product_id": p, "text": t, "payload": pl} for i, u, p, t, pl in rows]


def queue_kit(conn, uid: int, request: dict, text: str) -> int:
    """Смета комплекта в очередь бота: бот пришлёт её пользователю файлом Excel."""
    from psycopg.types.json import Jsonb
    return conn.execute("""INSERT INTO notification (subscription_id, user_id, product_id, text, payload)
                           VALUES (NULL, %s, 0, %s, %s) RETURNING id""", (uid, text, Jsonb({"kit": request}))).fetchone()[0]


def mark_sent(conn, nid: int) -> None:
    conn.execute("UPDATE notification SET sent_at = %s WHERE id = %s", (datetime.now(timezone.utc), nid))
