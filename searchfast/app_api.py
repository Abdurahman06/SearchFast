"""API для клиентских приложений (Telegram-бот и Mini App).

Открытые методы (поиск, карточка, аналоги, сравнение) работают без входа.
Персональные (список сравнения, подписки) требуют пользователя Telegram:

    Authorization: tma <initData>                    — из Mini App, подпись проверяется по токену бота
    Authorization: bot <секрет> + X-Telegram-User    — от Telegram-бота
    Authorization: dev <id>                          — только при SF_DEV_AUTH=1 (демонстрация в браузере)

Переменные окружения: SF_BOT_TOKEN — токен бота (тот же, что у бота).
"""

from __future__ import annotations

import os
import time
import re
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field

from . import app_store as store
from .analogs import COMPATIBLE, DEFAULT_GROUP_WEIGHTS, Verdict, _criteria, _show, _value, rank
from .demo_api import GROUPS_RU, TIER_RU, _card, _lock, _offer, _specs, _init
from .dictionary import attribute, category
from .tgauth import AuthError, TgUser, bot_secret, validate_init_data

router = APIRouter()


def _token() -> str:
    return os.environ.get("SF_BOT_TOKEN", "")


def current_user(authorization: str | None = Header(None),
                 x_telegram_user: str | None = Header(None)) -> TgUser:
    scheme, _, value = (authorization or "").partition(" ")
    scheme = scheme.lower()
    try:
        if scheme == "tma":
            user = validate_init_data(value, _token())
        elif scheme == "bot" and _token() and value == bot_secret(_token()) and (x_telegram_user or "").isdigit():
            user = TgUser(int(x_telegram_user))
        elif scheme == "dev" and os.environ.get("SF_DEV_AUTH") == "1" and value.isdigit():
            user = TgUser(int(value), "Демо")
        else:
            raise AuthError("нужен вход через Telegram")
    except AuthError as e:
        raise HTTPException(401, str(e)) from None
    with _lock:
        st = _init()
        store.upsert_user(st["conn"], user.id, user.first_name or None, user.username)
        st["conn"].commit()
    return user


def bot_only(authorization: str | None = Header(None)) -> None:
    scheme, _, value = (authorization or "").partition(" ")
    if not (_token() and scheme.lower() == "bot" and value == bot_secret(_token())):
        raise HTTPException(401, "метод доступен только боту")


def _item(st: dict, pid: int):
    it = st["items"].get(pid)
    if it is None:
        raise HTTPException(404, "товар не найден")
    return it


# ------------------------------------------------------------------ карточка товара

@router.get("/api/products/{pid}")
def product(pid: int):
    with _lock:
        st = _init()
        it, conn = _item(st, pid), st["conn"]
        ev = {}
        conflicts = []
        for code, conflict, n, evidence, sup in conn.execute(
                """SELECT a.code, pa.has_conflict, pa.sources_count, ae.evidence, s.name
                   FROM product_attribute pa JOIN attribute a ON a.id = pa.attribute_id
                   LEFT JOIN attribute_extraction ae ON ae.id = pa.best_extraction_id
                   LEFT JOIN supplier_item si ON si.id = ae.supplier_item_id
                   LEFT JOIN supplier s ON s.id = si.supplier_id
                   WHERE pa.product_id = %s""", (pid,)).fetchall():
            if conflict:
                if attribute(code).name_ru not in conflicts:
                    conflicts.append(attribute(code).name_ru)
            else:
                ev.setdefault(code, {"evidence": evidence, "supplier": sup, "sources": n})
        names = conn.execute(
            """SELECT s.name, si.title, si.mpn_raw FROM supplier_item si JOIN supplier s ON s.id = si.supplier_id
               WHERE si.product_id = %s ORDER BY s.name""", (pid,)).fetchall()
        hist = conn.execute(
            """SELECT s.name, oh.price, oh.stock_status, oh.recorded_at FROM offer_history oh
               JOIN offer o ON o.id = oh.offer_id JOIN supplier_item si ON si.id = o.supplier_item_id
               JOIN supplier s ON s.id = si.supplier_id
               WHERE si.product_id = %s ORDER BY oh.recorded_at""", (pid,)).fetchall()
        mpn = conn.execute("SELECT mpn FROM product WHERE id = %s", (pid,)).fetchone()[0]
        conn.rollback()
    specs = []
    for ca in category(it.category).attributes:
        v = it.attrs.get(ca.attribute)
        if v is None:
            continue
        e = ev.get(ca.attribute, {})
        specs.append({"name": attribute(ca.attribute).name_ru, "value": _show(ca.attribute, v),
                      "critical": ca.critical, "evidence": e.get("evidence"), "supplier": e.get("supplier"),
                      "sources": e.get("sources", 1)})
    history = [{"supplier": s, "price": float(p) if p is not None else None, "stock": st_, "at": t.isoformat()}
               for s, p, st_, t in hist]
    for o in it.offers:     # текущее состояние — последняя точка графика
        if o.checked_at:
            history.append({"supplier": o.supplier, "price": o.price, "stock": o.stock_status,
                            "at": o.checked_at.isoformat()})
    history.sort(key=lambda h: h["at"])
    return {**_card(pid, it), "mpn": mpn, "specs": specs, "conflicts": conflicts,
            "supplier_titles": [{"supplier": s, "title": t, "mpn": m} for s, t, m in names],
            "price_history": history}


# ------------------------------------------------------------------ сравнение (TOPSIS)

class CompareRequest(BaseModel):
    ids: list[int] = Field(min_length=2, max_length=10)
    weights: dict[str, float] | None = None
    fresh_days: int = Field(7, ge=1, le=60)


def _display(code: str, src: str, v: Verdict) -> str:
    kind, _, key = src.partition(":")
    if kind == "offer":
        o = v.offer
        val = None if o is None else {"price": o.price, "lead_time": o.lead_time_days, "warranty": o.warranty_months}[key]
        if val is None:
            return "—"
        return {"price": f"{val:,.0f} ₽".replace(",", " "), "lead_time": f"{val} дн.", "warranty": f"{val} мес."}[key]
    if kind == "item":
        return TIER_RU.get(v.item.brand_tier or "", "—")
    raw = v.item.attrs.get(key)
    return "—" if raw is None else _show(key, raw)


@router.post("/api/compare")
def compare(req: CompareRequest):
    weights = {**DEFAULT_GROUP_WEIGHTS, **(req.weights or {})}
    if sum(weights.values()) <= 0 or min(weights.values()) < 0:
        raise HTTPException(400, "веса должны быть неотрицательными и не все нулевые")
    with _lock:
        st = _init()
        items = [_item(st, i) for i in dict.fromkeys(req.ids)]
    cats = {it.category for it in items}
    if len(cats) > 1:
        raise HTTPException(400, "сравнивать можно товары одной категории: "
                                 + ", ".join(sorted(category(c).name_ru for c in cats)))
    cat = cats.pop()
    t = time.perf_counter()
    ranking = rank([Verdict(it, COMPATIBLE, []) for it in items], cat, weights, fresh_days=req.fresh_days)
    ms = (time.perf_counter() - t) * 1000
    crit_src = _criteria(cat, weights)
    total = sum(weights.values())
    criteria = [{"code": c.code, "name": GROUPS_RU.get(c.code) or attribute(c.code).name_ru, "kind": c.kind,
                 "kind_ru": "меньше — лучше" if c.kind == "cost" else "больше — лучше",
                 "weight": round(c.weight / total, 3)} for c, _ in crit_src]
    rows = []
    for v in ranking.verdicts:
        pid = int(v.item.id[1:])
        rows.append({"id": pid, "title": v.item.title, "brand": v.item.brand, "rank": v.rank,
                     "closeness": round(v.closeness, 4) if v.closeness is not None else None,
                     "pareto": not v.dominated_by, "offer": _offer(v.offer),
                     "values": [_display(c.code, src, v) for c, src in crit_src],
                     "raw": [_value(v, src) for _, src in crit_src],
                     "imputed": [GROUPS_RU.get(c) or attribute(c).name_ru for c in v.imputed],
                     "dominated_by": [int(d[1:]) for d in v.dominated_by]})
    return {"category": cat, "category_ru": category(cat).name_ru, "criteria": criteria, "rows": rows,
            "no_offer": [{"id": int(v.item.id[1:]), "title": v.item.title} for v in ranking.excluded_no_offer],
            "weights": {GROUPS_RU[k]: round(v / total, 3) for k, v in weights.items()}, "took_ms": round(ms, 1)}


# ------------------------------------------------------------------ персональное: список сравнения и подписки

def _short(st: dict, pid: int) -> dict[str, Any] | None:
    it = st["items"].get(pid)
    return None if it is None else {k: v for k, v in _card(pid, it).items() if k != "offers"}


@router.get("/api/me")
def me(user: TgUser = Depends(current_user)):
    with _lock:
        st = _init()
        conn = st["conn"]
        cmp_ids = store.compare_list(conn, user.id)
        subs = store.subscriptions(conn, user.id)
        conn.rollback()
        for s in subs:
            s["product"] = _short(st, s["product_id"])
        return {"user": {"id": user.id, "first_name": user.first_name, "username": user.username},
                "compare": [c for c in (_short(st, i) for i in cmp_ids) if c],
                "subscriptions": [s for s in subs if s["product"]]}


class CompareItem(BaseModel):
    product_id: int


@router.post("/api/me/compare")
def compare_add(body: CompareItem, user: TgUser = Depends(current_user)):
    with _lock:
        st = _init()
        it = _item(st, body.product_id)
        conn = st["conn"]
        current = [st["items"].get(i) for i in store.compare_list(conn, user.id)]
        other = {c.category for c in current if c is not None and c.category != it.category}
        if other:      # список сравнения — одна категория; при смене категории начинаем заново
            store.compare_remove(conn, user.id)
        store.compare_add(conn, user.id, body.product_id)
        ids = store.compare_list(conn, user.id)
        conn.commit()
    return {"ok": True, "compare": ids, "reset": bool(other)}


@router.delete("/api/me/compare/{pid}")
def compare_remove(pid: int, user: TgUser = Depends(current_user)):
    with _lock:
        st = _init()
        store.compare_remove(st["conn"], user.id, None if pid == 0 else pid)
        ids = store.compare_list(st["conn"], user.id)
        st["conn"].commit()
    return {"ok": True, "compare": ids}


class SubscribeRequest(BaseModel):
    product_id: int
    kind: str = "any_change"
    target_price: float | None = Field(None, gt=0)


@router.post("/api/me/subscriptions")
def subscribe(body: SubscribeRequest, user: TgUser = Depends(current_user)):
    if body.kind not in store.KINDS:
        raise HTTPException(400, f"kind: {' | '.join(store.KINDS)}")
    with _lock:
        st = _init()
        it = _item(st, body.product_id)
        sid = store.subscribe(st["conn"], user.id, it, body.kind, body.target_price)
        st["conn"].commit()
    return {"ok": True, "id": sid, "kind_ru": store.KIND_RU[body.kind]}


@router.delete("/api/me/subscriptions/{sid}")
def unsubscribe(sid: int, user: TgUser = Depends(current_user)):
    with _lock:
        st = _init()
        ok = store.unsubscribe(st["conn"], user.id, sid)
        st["conn"].commit()
    if not ok:
        raise HTTPException(404, "подписка не найдена")
    return {"ok": True}


# ------------------------------------------------------------------ уведомления (для бота)

@router.get("/api/notifications/pending", dependencies=[Depends(bot_only)])
def notifications_pending(limit: int = 50):
    with _lock:
        st = _init()
        rows = store.pending_notifications(st["conn"], limit)
        st["conn"].rollback()
    return rows


@router.post("/api/notifications/{nid}/sent", dependencies=[Depends(bot_only)])
def notification_sent(nid: int):
    with _lock:
        st = _init()
        store.mark_sent(st["conn"], nid)
        st["conn"].commit()
    return {"ok": True}


# ------------------------------------------------------------------ голосовой поиск и поиск по фото

MAX_AUDIO = 10 * 1024 * 1024
MAX_IMAGE = 15 * 1024 * 1024


def _read(upload: UploadFile, limit: int, what: str) -> bytes:
    data = upload.file.read(limit + 1)
    if not data:
        raise HTTPException(400, f"пустой файл {what}")
    if len(data) > limit:
        raise HTTPException(413, f"{what} больше {limit // 1024 // 1024} МБ")
    return data


@router.post("/api/search/voice")
def search_voice(audio: UploadFile = File(...), k: int = Form(10)):
    """Голосовой запрос → текст (Whisper на процессоре) → обычный гибридный поиск."""
    from . import media
    from .demo_api import search as text_search
    tr = media.transcribe(_read(audio, MAX_AUDIO, "аудио"))
    if not tr.text:
        raise HTTPException(422, "Не удалось разобрать речь. Скажите название или артикул ещё раз.")
    res = text_search(q=tr.text[:200], mode="hybrid", k=max(1, min(k, 50)))
    return {"recognized": tr.text, "audio_s": tr.duration_s, "asr_ms": tr.took_ms, **res}


@router.post("/api/search/photo")
def search_photo(image: UploadFile = File(...), k: int = Form(10)):
    """Фото устройства → что это (CLIP) + текст на фото (OCR) → поиск.

    1) на фото виден артикул из каталога — точный поиск по артикулу;
    2) иначе распознаётся вид устройства (купольная камера, коммутатор для стойки…), к запросу
       добавляется бренд, если он читается на фото;
    3) на фото не оборудование из каталога — честный ответ «такого нет» с тем, что распознано.
    """
    from . import media, vision
    from .demo_api import search as text_search
    data = _read(image, MAX_IMAGE, "фото")
    ph = media.read_photo(data)
    seen = vision.recognize(data)
    lines = [t for t, _ in ph.lines]
    with _lock:
        st = _init()
        codes = media.find_codes(lines, st["engine"].sku.keys())
        brands = sorted({it.brand for it in st["items"].values() if it.brand}, key=len, reverse=True)
    flat = re.sub(r"[^0-9a-zа-я]", "", " ".join(lines).lower())
    brand = next((b for b in brands if len(b) >= 3 and re.sub(r"[^0-9a-zа-я]", "", b.lower()) in flat), None)
    info = {"label": seen.label, "category": seen.category, "confidence": seen.confidence,
            "category_confidence": seen.category_conf, "alternatives": seen.alternatives, "ms": seen.took_ms}
    base = {"ocr_lines": lines, "codes": codes, "brand": brand, "vision": info, "ocr_ms": ph.took_ms}
    kk = max(1, min(k, 50))
    if codes:
        return {**base, "matched_by": "artikul", **text_search(q=" ".join(codes[:3]), mode="hybrid", k=kk)}
    if seen.in_catalog:
        q = f"{seen.query} {brand}" if brand else seen.query
        return {**base, "matched_by": "vision", **text_search(q=q, mode="hybrid", k=kk)}
    # не оборудование из каталога
    return {**base, "matched_by": "none", "query": "", "mode": "hybrid", "timings_ms": {}, "hits": [],
            "understood": {"category": None, "category_ru": None, "constraints": [], "expansions": [],
                           "exact_sku": False, "out_of_domain": True}}


# ------------------------------------------------------------------ система под объект (комплект видеонаблюдения)

class KitBody(BaseModel):
    text: str | None = Field(None, max_length=300)
    cameras: int | None = Field(None, ge=1, le=64)
    outdoor: bool | None = None
    resolution: float | None = Field(None, ge=1, le=12)
    days: int | None = Field(None, ge=1, le=365)
    trace_m: float | None = Field(None, ge=3, le=100)
    budget: float | None = Field(None, gt=0)
    one_shop: bool | None = None
    fixed: dict[str, int] | None = None


def _kit_request(body: KitBody):
    from .kits import KitRequest, parse_kit
    req, understood = parse_kit(body.text) if body.text else (KitRequest(), [])
    for f in ("cameras", "outdoor", "resolution", "days", "trace_m", "budget", "one_shop"):
        v = getattr(body, f)
        if v is not None:
            setattr(req, f, v)
    req.fixed = {k: int(v) for k, v in (body.fixed or {}).items() if k in ("camera", "nvr", "switch", "hdd", "cable")}
    return req.clean(), understood


def _build(body: KitBody) -> dict:
    from .kits import build_kit
    req, understood = _kit_request(body)
    t = time.perf_counter()
    with _lock:
        st = _init()
        kit = build_kit(st["items"], req)
    kit["understood"] = understood
    kit["took_ms"] = round((time.perf_counter() - t) * 1000)
    return kit


@router.post("/api/kit")
def kit(body: KitBody):
    """Подбор системы видеонаблюдения под объект: комплект, проверки совместимости, корзина по магазинам."""
    return _build(body)


def _xlsx_response(kit: dict):
    from fastapi.responses import Response
    from .kit_export import kit_xlsx
    name = f"smeta_{kit['request']['cameras']}cam.xlsx"
    return Response(kit_xlsx(kit), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/api/kit/xlsx")
def kit_xlsx_post(body: KitBody):
    return _xlsx_response(_build(body))


@router.get("/api/kit/xlsx")
def kit_xlsx_get(q: str):
    """Тот же файл по ссылке (для Telegram.WebApp.downloadFile): q — параметры комплекта в JSON (base64url)."""
    import base64
    import json
    try:
        data = json.loads(base64.urlsafe_b64decode(q + "=" * (-len(q) % 4)).decode("utf-8"))
        body = KitBody(**data)
    except Exception:      # noqa: BLE001
        raise HTTPException(400, "неверные параметры комплекта") from None
    return _xlsx_response(_build(body))


@router.post("/api/me/kit/send")
def kit_send(body: KitBody, user: TgUser = Depends(current_user)):
    """Смета в чат: бот пришлёт пользователю файл Excel с пояснением."""
    from .kit_export import kit_title
    kit = _build(body)
    s = kit["summary"]
    text = (f"Смета: {kit_title(kit)}\nИтого {kit['total']:,.0f} ₽ · поставщики: {', '.join(kit['shops'])}\n"
            f"Проверки: ✓ {s['ok']}  ? {s['check']}  ✗ {s['fail']}").replace(",", " ")
    with _lock:
        st = _init()
        nid = store.queue_kit(st["conn"], user.id, kit["request"], text)
        st["conn"].commit()
    return {"ok": True, "id": nid}
