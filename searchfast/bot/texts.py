"""Тексты сообщений бота (чистые функции — проверяются тестами без Telegram)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape

MSK = timezone(timedelta(hours=3))
FRESH_DAYS = 7

STATUS_ICON = {"compatible": "✅", "needs_check": "❓", "incompatible": "⛔"}

HELP = (
    "<b>SearchFast</b> — подбор сетевого оборудования и видеонаблюдения у поставщиков Крыма.\n\n"
    "Напишите, что ищете, — артикулом или своими словами, <b>скажите голосом</b> "
    "или <b>пришлите фото</b> шильдика, коробки или ценника:\n"
    "• <code>TL-SG1008P</code>\n"
    "• <code>коммутатор 8 портов poe</code>\n"
    "• <code>диск для видеонаблюдения 4 тб</code>\n\n"
    "У найденного товара можно посмотреть характеристики с источником, подобрать "
    "<b>совместимые аналоги</b>, добавить в <b>сравнение</b> и <b>следить за ценой</b>.\n\n"
    "/compare — список сравнения\n/subs — мои подписки\n/status — актуальность данных\n/help — эта справка"
)


def when(iso: str | None) -> str:
    """Дата и время по Москве."""
    if not iso:
        return "—"
    return datetime.fromisoformat(iso).astimezone(MSK).strftime("%d.%m %H:%M")


def stale(iso: str | None, now: datetime | None = None) -> bool:
    if not iso:
        return False
    return (now or datetime.now(timezone.utc)) - datetime.fromisoformat(iso) > timedelta(days=FRESH_DAYS)


def price(p: float | None) -> str:
    return "—" if p is None else f"{p:,.0f}".replace(",", " ") + " ₽"


def _name(c: dict) -> str:
    t, b = c["title"], c.get("brand")
    return escape(t if not b or b.lower() in t.lower() else f"{b} {t}")


def _best(c: dict) -> str:
    b = c.get("best")
    if not b:
        return "нет свежих предложений"
    return f"{price(b['price'])} · {escape(b['supplier'])} · {escape(b['stock'])}"


def search_results(data: dict, limit: int = 5) -> str:
    u = data["understood"]
    if u.get("out_of_domain"):
        return ("По этому запросу в каталоге ничего нет: здесь сетевое оборудование, видеонаблюдение, "
                "жёсткие диски, кабель и SFP-модули.")
    hits = data["hits"][:limit]
    if not hits:
        return "Ничего не нашлось. Попробуйте артикул или опишите задачу иначе."
    head = []
    if u.get("category_ru"):
        head.append(f"Категория: <b>{escape(u['category_ru'])}</b>")
    if u.get("constraints"):
        head.append("Требования: " + ", ".join(f"{escape(c['name'])} — {escape(c['value'])}"
                                                for c in u["constraints"]))
    lines = ["\n".join(head)] if head else []
    for i, h in enumerate(hits, 1):
        mark = " · точное совпадение артикула" if h.get("exact_sku") else ""
        lines.append(f"<b>{i}.</b> {_name(h)}\n    {_best(h)}{mark}")
    lines.append("Нажмите номер, чтобы открыть товар.")
    return "\n\n".join(lines)


def product_card(p: dict) -> str:
    out = [f"<b>{_name(p)}</b>", f"{escape(p['category_ru'])}" + (f" · {escape(p['tier'])}" if p.get("tier") else "")]
    if p.get("mpn"):
        out[-1] += f" · <code>{escape(p['mpn'])}</code>"
    offers = p.get("offers") or []
    if offers:
        out.append("\n<b>Предложения</b>")
        for o in offers[:4]:
            old = " ⚠️ цена устарела" if stale(o.get("checked_at")) else ""
            out.append(f"• {price(o['price'])} — {escape(o['supplier'])}, {escape(o['stock'])}, "
                       f"проверено {when(o.get('checked_at'))}{old}")
    else:
        out.append("\nАктуальных предложений нет.")
    specs = p.get("specs") or []
    if specs:
        out.append("\n<b>Характеристики</b>")
        for s in specs[:10]:
            star = "★ " if s.get("critical") else ""
            out.append(f"• {star}{escape(s['name'])}: {escape(s['value'])}")
        if len(specs) > 10:
            out.append(f"…и ещё {len(specs) - 10} — в приложении")
    if p.get("conflicts"):
        out.append("⚠️ Поставщики расходятся: " + escape(", ".join(p["conflicts"])))
    out.append("\n★ — критичные для совместимости характеристики")
    return "\n".join(out)


def analogs(data: dict, limit: int = 5) -> str:
    o = data["original"]
    out = [f"Аналоги для <b>{_name(o)}</b>"]
    if o.get("gaps"):
        out.append("У оригинала неизвестно: " + escape(", ".join(o["gaps"])) + " — часть проверок невозможна.")
    comp, check = data["compatible"], data["needs_check"]
    if not comp and not check:
        out.append("\nСовместимых аналогов со свежими ценами не найдено.")
    for title, rows, icon in (("Совместимы", comp, "✅"), ("Требуют уточнения", check, "❓")):
        if not rows:
            continue
        out.append(f"\n{icon} <b>{title}</b> ({len(rows)})")
        for v in rows[:limit]:
            line = f"• {_name(v)} — {price(v['offer']['price'] if v.get('offer') else None)}"
            if v.get("offer"):
                line += f", {escape(v['offer']['supplier'])}"
            if v.get("closeness") is not None:
                line += f" · оценка {v['closeness']:.2f}"
            out.append(line)
            if title != "Совместимы" and v.get("problems"):
                out.append("   уточнить: " + escape("; ".join(v["problems"][:2])))
    if data.get("incompatible"):
        out.append(f"\n⛔ Несовместимы: {len(data['incompatible'])} (причины — в приложении)")
    out.append("\nОценка — близость к идеальному варианту по методу TOPSIS (цена, характеристики, "
               "производитель, гарантия, срок).")
    return "\n".join(out)


def comparison(data: dict) -> str:
    out = [f"<b>Сравнение: {escape(data['category_ru'])}</b>"]
    for r in data["rows"]:
        par = "" if r["pareto"] else " · уступает другому варианту"
        out.append(f"{r['rank']}. {escape(r['title'])} — {price(r['offer']['price'] if r.get('offer') else None)}"
                   f" · оценка {r['closeness']:.2f}{par}")
    for r in data.get("no_offer", []):
        out.append(f"— {escape(r['title'])}: нет свежей цены, в расчёт не вошёл")
    w = ", ".join(f"{escape(k)} {v:.0%}" for k, v in data["weights"].items() if v)
    out.append(f"\nВеса: {w}")
    return "\n".join(out)


def subscriptions(subs: list[dict]) -> str:
    if not subs:
        return "Подписок нет. Откройте товар и нажмите «🔔 Следить»."
    out = ["<b>Мои подписки</b>"]
    for i, s in enumerate(subs, 1):
        out.append(f"{i}. {_name(s['product'])} — {escape(s['kind_ru'])}, сейчас {price(s['last_price'])}")
    return "\n".join(out)


def status(s: dict) -> str:
    out = [f"В каталоге <b>{s['products']}</b> товаров."]
    for sup in s["suppliers"]:
        out.append(f"• {escape(sup['name'])}: предложений {sup['offers']}, обновлено {when(sup['synced_at'])} МСК")
    out.append("Цены старше 7 дней в подборе не участвуют.")
    return "\n".join(out)


def voice_head(d: dict) -> str:
    return f"Распознал: «{escape(d['recognized'])}»"


def photo_head(d: dict) -> str:
    v = d.get("vision") or {}
    if d.get("codes"):
        head = "На фото артикул: " + ", ".join(f"<code>{escape(c)}</code>" for c in d["codes"][:3])
        return head + (f"\n({escape(v['label'])})" if v.get("category") else "")
    if d.get("matched_by") == "vision":
        sure = "" if v["category_confidence"] >= 0.6 else " — не уверен, проверьте варианты ниже"
        brand = f", бренд {escape(d['brand'])}" if d.get("brand") else ""
        return f"На фото: <b>{escape(v['label'])}</b>{brand}{sure}"
    return (f"На фото, похоже, {escape(v.get('label', 'не оборудование'))}. Такого в каталоге нет.\n"
            "Пришлите фото коммутатора, камеры, регистратора, диска, SFP-модуля или кабеля — "
            "лучше вместе с наклейкой, где указана модель.")


# Запрос на подбор системы: «собери видеонаблюдение на 8 камер», «смета на 4 камеры в офис», «комплект…»
KIT_INTENT = r"(?i)(собер|комплект|смет|систем\w* видеонаблюд|видеонаблюдени\w* на \d|под объект)[^\n]{0,200}камер|\d+\s*(?:уличн\w*|ip\s*)?камер[^\n]{0,80}(архив|запис|дн|сут|бюджет)"
KIT_HELP = ("Опишите объект одной фразой — я соберу систему видеонаблюдения и пришлю смету:\n"
            "<code>/kit 8 уличных камер 4 Мп, запись 30 дней, трасса 25 м, бюджет 100 тысяч</code>\n\n"
            "Подберу камеры, регистратор, диски, PoE-коммутатор и кабель у поставщиков Крыма и проверю, "
            "что всё совместимо: каналы, поток, объём архива, бюджет PoE, медь в кабеле.")
_ICON = {"ok": "✅", "check": "❓", "fail": "⛔"}


def kit(k: dict) -> str:
    from ..kit_export import kit_title
    out = [f"<b>{escape(kit_title(k))}</b>"]
    if k.get("understood"):
        out.append("Понял: " + escape(", ".join(k["understood"])))
    if not k["items"]:
        out.append("\nСобрать комплект не получилось.")
    for l in k["items"]:
        out.append(f"• {escape(l['role_ru'])}: {escape(l['title'][:70])}\n   {l['qty']} {escape(l.get('unit', 'шт'))} × "
                   f"{price(l['unit_price'])} = <b>{price(l['sum'])}</b> · {escape(l['supplier'])}")
    if k["items"]:
        out.append(f"\n<b>Итого: {price(k['total'])}</b> · магазинов: {len(k['shops'])}")
    if k.get("note"):
        out.append(escape(k["note"]))
    out.append("\n<b>Проверки</b>")
    for c in k["checks"]:
        out.append(f"{_ICON[c['status']]} {escape(c['name'])}: {escape(c['detail'])}")
    s = k["summary"]
    out.append(f"\nВыполнено {s['ok']}, уточнить {s['check']}, не выполнено {s['fail']}. Потоки и потребление — "
               "типовые оценки, где у товара не указано.")
    return "\n".join(out)
