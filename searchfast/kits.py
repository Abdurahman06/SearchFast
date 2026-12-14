"""Подбор системы видеонаблюдения под объект: комплект из разных категорий с проверкой совместимости
между ними и самой выгодной корзиной по магазинам.

Запрос: «видеонаблюдение на 8 уличных камер, 4 Мп, запись 30 дней, трасса 25 м, бюджет 100 тысяч».
Ответ: камеры, регистратор, жёсткие диски, PoE-коммутатор (если у регистратора нет PoE-портов) и кабель —
с количеством, ценами и поставщиками, плюс список проверок:

    • каналы регистратора ≥ числа камер;
    • входящий поток регистратора ≥ суммарного потока камер;
    • объём дисков ≥ архива (поток × время), диски влезают в отсеки и не больше максимума регистратора;
    • порты PoE и бюджет PoE коммутатора (или регистратора) ≥ потребления камер с запасом 20 %;
    • uplink коммутатора гигабитный, если суммарный поток больше 90 Мбит/с;
    • кабель медный (для PoE омеднённый алюминий CCA не годится), категории не ниже 5e, хватает метража.

Неизвестная характеристика не засчитывается как выполненная: проверка получает статус «уточнить»,
а оценка (например, потребление камеры) явно помечается как типовая.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field

from .analogs import Item, best_offer

# Типовой поток H.265 при 25 к/с, обычная сцена: ~1 Мбит/с на мегапиксель; H.264 — в 1,7 раза больше
MBPS_PER_MP_H265 = 1.0
H264_FACTOR = 1.7
DEFAULT_CAM_POWER_W = {"outdoor": 7.0, "indoor": 5.0}     # типовое потребление с ИК-подсветкой
POE_RESERVE = 1.2                                            # запас бюджета PoE
ARCHIVE_RESERVE = 1.1                                        # запас объёма дисков (служебные данные, пики)
CABLE_RESERVE = 1.1
# Непроверенная характеристика не запрещает вариант, но делает его «дороже» при выборе: проверенный выигрывает,
# если разница в цене меньше штрафа
UNVERIFIED_PENALTY = 0.15
NONSURV_PENALTY = (0.0, 0.15, 0.35)      # диск: для видеонаблюдения / не указано / для ПК
OK, CHECK, FAIL = "ok", "check", "fail"
ROLE_RU = {"camera": "IP-камера", "nvr": "Видеорегистратор", "hdd": "Жёсткий диск",
           "switch": "PoE-коммутатор", "cable": "Кабель витая пара"}


@dataclass
class KitRequest:
    cameras: int = 4
    outdoor: bool = True
    resolution: float = 4.0          # минимальное разрешение камер, Мп
    days: int = 30                   # глубина архива
    trace_m: float = 30.0            # средняя длина трассы до камеры, м
    budget: float | None = None
    one_shop: bool = False           # всё в одном магазине
    fixed: dict = field(default_factory=dict)   # роль → id товара, выбранного пользователем

    def clean(self) -> "KitRequest":
        self.cameras = max(1, min(int(self.cameras), 64))
        self.days = max(1, min(int(self.days), 365))
        self.resolution = max(1.0, min(float(self.resolution), 12.0))
        self.trace_m = max(3.0, min(float(self.trace_m), 100.0))   # PoE по меди — до 100 м
        return self


# ------------------------------------------------------------------ разбор запроса словами

_NUM = r"(\d+(?:[.,]\d+)?)"


def parse_kit(text: str) -> tuple[KitRequest, list[str]]:
    """Свободный текст → параметры. Возвращает также список того, что удалось понять (для показа)."""
    t = text.lower().replace("ё", "е")
    r, seen = KitRequest(), []
    m = re.search(r"(\d{1,2})\s*(?:шт\w*\s*)?(?:[а-я]+\s+){0,2}(?:ip[- ]?)?(?:видео)?камер", t)
    if m:
        r.cameras = int(m.group(1)); seen.append(f"камер: {r.cameras}")
    if re.search(r"внутр|в помещени|в офис|в квартир|в магазин", t):
        r.outdoor = False; seen.append("в помещении")
    elif re.search(r"улиц|уличн|наружн|на фасад|снаруж|двор|склад|парковк|периметр", t):
        r.outdoor = True; seen.append("уличные")
    m = re.search(_NUM + r"\s*(?:мп|mp|мегапикс)", t)
    if m:
        r.resolution = float(m.group(1).replace(",", ".")); seen.append(f"от {r.resolution:g} Мп")
    m = re.search(r"(\d{1,3})\s*(?:дн|сут)", t) or re.search(r"(?:архив|запис\w*)\D{0,12}(\d{1,3})", t)
    if m:
        r.days = int(m.group(1)); seen.append(f"архив {r.days} дн.")
    m = re.search(r"(?:трасс\w*|кабел\w*|расстояни\w*)\D{0,12}" + _NUM + r"\s*(?:м|метр)", t) \
        or re.search(_NUM + r"\s*(?:м|метр\w*)\s+(?:до|на)\s+камер", t)
    if m:
        r.trace_m = float(m.group(1).replace(",", ".")); seen.append(f"трасса ~{r.trace_m:g} м")
    m = re.search(r"бюджет\D{0,12}" + _NUM + r"\s*(тыс|т\.?р|к\b|млн)?", t) or re.search(r"до\s+" + _NUM + r"\s*(тыс|т\.?р|к\b)\s*(?:руб|р\b|₽)?", t)
    if m:
        v = float(m.group(1).replace(",", "."))
        mult = {"тыс": 1000, "к": 1000, "млн": 1_000_000}.get((m.group(2) or "").rstrip(".").replace("т.р", "тыс").replace("тр", "тыс"), 1)
        if (m.group(2) or "").startswith("т"):
            mult = 1000
        r.budget = v * mult if v * mult >= 1000 else v * 1000
        seen.append(f"бюджет {r.budget:,.0f} ₽".replace(",", " "))
    if re.search(r"одн\w+ магазин|в одном месте", t):
        r.one_shop = True; seen.append("в одном магазине")
    return r.clean(), seen


# ------------------------------------------------------------------ расчёты

def stream_mbps(resolution: float, codecs) -> float:
    h265 = bool(codecs) and any(c in ("h265", "h265p") for c in (codecs if isinstance(codecs, tuple) else (codecs,)))
    return resolution * MBPS_PER_MP_H265 * (1.0 if h265 or not codecs else H264_FACTOR)


def archive_tb(total_mbps: float, days: int) -> float:
    return total_mbps * 86400 * days / 8 / 1e6 * ARCHIVE_RESERVE


@dataclass
class Check:
    name: str
    status: str
    detail: str


def _offer(it: Item):
    return best_offer(it)


def _price(it: Item) -> float:
    o = _offer(it)
    return o.price if o else math.inf


def _fmt(x: float, unit: str = "") -> str:
    s = f"{x:,.1f}".replace(",", " ").replace(".0", "") if x < 100 else f"{x:,.0f}".replace(",", " ")
    return s + (f" {unit}" if unit else "")


# ------------------------------------------------------------------ подбор

class Picker:
    def __init__(self, items: dict[int, Item], shop: str | None = None):
        self.items, self.shop = items, shop

    def pool(self, cat: str) -> list[tuple[int, Item]]:
        out = []
        for pid, it in self.items.items():
            if it.category != cat:
                continue
            o = _offer(it)
            if o is None or (self.shop and o.supplier != self.shop and
                             not any(x.supplier == self.shop and x.price > 0 for x in it.offers)):
                continue
            out.append((pid, it))
        return out

    def price(self, it: Item) -> float:
        if not self.shop:
            return _price(it)
        ps = [o.price for o in it.offers if o.supplier == self.shop and o.price > 0 and o.stock_status != "out_of_stock"]
        return min(ps) if ps else math.inf

    def supplier(self, it: Item) -> str:
        return self.shop or (_offer(it).supplier if _offer(it) else "")


_WIRELESS_RE = re.compile(r"wi-?fi|(?<![a-z])wf(?![a-z])|-wf|(?<![a-z0-9])4g(?![a-z0-9])|lte|(?<![a-z])sim(?![a-z])|беспроводн|"
                          r"аккумулятор|солнечн|батаре", re.IGNORECASE)
TB_PRICE = 2800.0        # ориентир цены 1 ТБ диска для видеонаблюдения — чтобы учитывать архив при выборе камеры


def _camera_ok(it: Item, req: KitRequest) -> tuple[bool, bool]:
    """(годится, всё проверено)"""
    a = it.attrs
    res = a.get("resolution_mp")
    if res is None or res < req.resolution - 0.05:      # разрешение — главное требование: без него не берём
        return False, False
    if a.get("poe_standard") is None and _WIRELESS_RE.search(it.title):   # Wi-Fi/4G-камеры — не для PoE-системы
        return False, False
    verified = res is not None
    if req.outdoor:
        ipr = a.get("ip_rating")
        if ipr is None:
            verified = False
    verified = verified and a.get("poe_standard") is not None
    return True, verified


def build_kit(items: dict[int, Item], req: KitRequest) -> dict:
    req = req.clean()
    shops = sorted({o.supplier for it in items.values() for o in it.offers})
    if req.one_shop:
        variants = []
        for shop in shops:
            k = _build(items, req, shop)
            if k["complete"]:
                variants.append(k)
        if variants:
            best = min(variants, key=lambda k: k["total"])
            best["note"] = f"Всё в одном магазине: {best['shops'][0]}"
            return best
        k = _build(items, req, None)
        k["note"] = "Ни один магазин не продаёт весь комплект — показана самая выгодная корзина по нескольким магазинам"
        return k
    k = _build(items, req, None)
    if not k["complete"] and req.fixed:
        # выбранная вручную позиция не вписывается в комплект — собираем без неё и говорим об этом
        dropped = [ROLE_RU.get(r, r).lower() for r in req.fixed]
        req.fixed = {}
        k = _build(items, req, None)
        k["note"] = f"Выбранная замена ({', '.join(dropped)}) не вписывается в комплект — подобран подходящий вариант"
    return k


def _build(items: dict[int, Item], req: KitRequest, shop: str | None) -> dict:
    P = Picker(items, shop)
    checks: list[Check] = []
    chosen: dict[str, tuple[int, Item, int]] = {}     # роль → (id, товар, количество)
    alts: dict[str, list[tuple[int, Item]]] = {}
    units: dict[str, str] = {}
    N = req.cameras

    def fixed(role: str, cat: str):
        pid = req.fixed.get(role)
        if pid is not None and int(pid) in items and items[int(pid)].category == cat:
            return int(pid), items[int(pid)]
        return None

    # --- камеры: годные по разрешению и защите; сначала полностью проверенные, затем дешёвые
    cams = []
    for pid, it in P.pool("cctv.ip_camera"):
        ok, verified = _camera_ok(it, req)
        if ok:
            # цена камеры + стоимость её архива: камера без H.265 или с лишним разрешением удорожает диски
            a = it.attrs
            store = archive_tb(stream_mbps(a.get("resolution_mp") or req.resolution, a.get("video_codec")), req.days) * TB_PRICE
            cams.append(((P.price(it) + store) * (1 + UNVERIFIED_PENALTY * (not verified)), P.price(it), pid, it))
    cams.sort(key=lambda x: x[0])
    if req.outdoor:     # для улицы — не ниже IP66, если известно
        cams = [c for c in cams if c[3].attrs.get("ip_rating") in (None, "ip66", "ip67", "ip68")]
    alts["camera"] = [(pid, it) for _, _, pid, it in cams[:6]]
    cam = fixed("camera", "cctv.ip_camera") or ((cams[0][2], cams[0][3]) if cams else None)
    if cam is None:
        return _result(req, P, chosen, alts, [Check("Камеры", FAIL, "Нет камер с нужным разрешением и свежей ценой")], shop)
    chosen["camera"] = (cam[0], cam[1], N)
    ca = cam[1].attrs
    per_cam = stream_mbps(ca.get("resolution_mp") or req.resolution, ca.get("video_codec"))
    total_mbps = per_cam * N
    power_w = ca.get("power_consumption")
    power_est = power_w is None
    power_w = power_w or DEFAULT_CAM_POWER_W["outdoor" if req.outdoor else "indoor"]
    need_poe_w = power_w * N * POE_RESERVE
    need_tb = archive_tb(total_mbps, req.days)
    res = ca.get("resolution_mp")
    checks.append(Check("Разрешение камер", OK if res else CHECK,
                        f"{_fmt(res, 'Мп')} ≥ {_fmt(req.resolution, 'Мп')}" if res else "разрешение не указано у товара — уточните"))
    if req.outdoor:
        ipr = ca.get("ip_rating")
        checks.append(Check("Уличное исполнение", OK if ipr else CHECK,
                            f"защита {ipr.upper()}" if ipr else "степень защиты IP не указана — уточните"))
    checks.append(Check("Питание камер по PoE", OK if ca.get("poe_standard") else CHECK,
                        "камера питается по PoE" if ca.get("poe_standard") else "поддержка PoE не указана — уточните"))

    # --- регистратор: каналы ≥ N; варианты «с PoE-портами» и «без»
    nvrs = []
    for pid, it in P.pool("cctv.nvr"):
        a = it.attrs
        ch = a.get("channels")
        if ch is not None and ch < N:
            continue
        inc = a.get("incoming_bitrate")
        if inc is not None and inc < total_mbps:
            continue
        verified = ch is not None and inc is not None and a.get("hdd_bays") is not None
        nvrs.append((not verified, P.price(it), pid, it))
    nvrs.sort(key=lambda x: (x[0], x[1]))
    alts["nvr"] = [(pid, it) for _, _, pid, it in nvrs[:6]]

    # --- PoE-коммутаторы
    sws = []
    for pid, it in P.pool("net.switch"):
        a = it.attrs
        if (a.get("poe_ports") or 0) < N:
            continue
        bud = a.get("poe_budget")
        if bud is not None and bud < need_poe_w:
            continue
        rj = a.get("ports_rj45")
        if rj is not None and rj < N + 1 and not (a.get("ports_sfp") or 0):
            continue
        sws.append((bud is None, P.price(it), pid, it))
    sws.sort(key=lambda x: (x[0], x[1]))
    alts["switch"] = [(pid, it) for _, _, pid, it in sws[:6]]

    # --- диски: пул один раз; конфигурация «k одинаковых дисков» подбирается под отсеки регистратора
    disk_pool = []
    for pid, it in P.pool("storage.hdd"):
        cap = it.attrs.get("capacity")
        if cap and it.attrs.get("disk_form") in (None, "3.5"):
            sc = it.attrs.get("surveillance_class")      # 0 — для видеонаблюдения, 1 — не указано, 2 — диск для ПК
            disk_pool.append((0 if sc else (2 if sc is False else 1), P.price(it), pid, it, cap))
    hd_fixed = fixed("hdd", "storage.hdd")

    def disk_config(bays: int, max_gb):
        """Самая выгодная конфигурация «k одинаковых дисков». Диски для ПК — только если иначе не собрать:
        они не рассчитаны на круглосуточную запись."""
        if hd_fixed:
            return _disk_config([(0, P.price(hd_fixed[1]), hd_fixed[0], hd_fixed[1], hd_fixed[1].attrs.get("capacity") or 1000)],
                                bays, None)
        return _disk_config([d for d in disk_pool if d[0] < 2], bays, max_gb) or _disk_config(disk_pool, bays, max_gb)

    def _disk_config(pool, bays: int, max_gb):
        best = None
        for unsurv, price, pid, it, cap in pool:
            if max_gb and cap > max_gb + 1e-6:
                continue
            k = max(1, math.ceil(need_tb * 1000 / cap))
            if k > bays:
                continue
            cand = (unsurv, price * k, pid, it, k)
            if best is None or cand[1] * (1 + NONSURV_PENALTY[cand[0]]) < best[1] * (1 + NONSURV_PENALTY[best[0]]):
                best = cand
        return best

    alts["hdd"] = [(pid, it) for _, _, pid, it, _ in sorted(disk_pool, key=lambda x: (x[0] > 0, x[1]))[:6]]

    # --- топология и комплект: регистратор (+ коммутатор, если у него мало PoE-портов) + диски — минимум общей цены,
    #     сначала варианты, где всё проверено
    nvr_choice = fixed("nvr", "cctv.nvr")
    sw_fixed = fixed("switch", "net.switch")
    sw_best = sw_fixed or ((sws[0][2], sws[0][3]) if sws else None)
    sw_unverified = (sw_fixed is None and bool(sws) and sws[0][0])
    options = []
    cand_nvrs = [(False, P.price(nvr_choice[1]), nvr_choice[0], nvr_choice[1])] if nvr_choice else nvrs[:60]
    for flag, price, pid, it in cand_nvrs:
        a = it.attrs
        dc = disk_config(int(a.get("hdd_bays") or 1), a.get("hdd_max_capacity"))
        if dc is None:
            continue
        poe = a.get("poe_ports") or 0
        nonsurv = NONSURV_PENALTY[dc[0]]
        if poe >= N and not sw_fixed:
            total = price + dc[1]
            options.append((total * (1 + UNVERIFIED_PENALTY * flag + nonsurv), total, pid, it, None, dc))
        elif sw_best:
            total = price + dc[1] + P.price(sw_best[1])
            options.append((total * (1 + UNVERIFIED_PENALTY * (flag + sw_unverified) + nonsurv), total, pid, it, sw_best, dc))
    if not options:
        biggest = max((x[4] for x in disk_pool), default=0) / 1000
        checks.append(Check("Регистратор и архив", FAIL,
                            f"нет регистратора на {N} каналов, в который влезут диски на {_fmt(need_tb, 'ТБ')} "
                            f"(самый большой диск — {_fmt(biggest, 'ТБ')}); уменьшите срок архива или разрешение"))
        return _result(req, P, chosen, alts, checks, shop, total_mbps=total_mbps, need_tb=need_tb, need_poe_w=need_poe_w)
    options.sort(key=lambda x: x[0])
    _, _, npid, nvr, sw, dconf = options[0]
    chosen["nvr"] = (npid, nvr, 1)
    # замены регистратора — только те, с которыми комплект собирается (с подходящими дисками)
    seen_nvr, alts["nvr"] = {npid}, []
    for o in options[1:]:
        if o[2] not in seen_nvr and len(alts["nvr"]) < 6:
            seen_nvr.add(o[2]); alts["nvr"].append((o[2], o[3]))
    na = nvr.attrs
    ch = na.get("channels")
    checks.append(Check("Каналы регистратора", OK if ch else CHECK,
                        f"{int(ch)} каналов ≥ {N} камер" if ch else "число каналов не указано — уточните"))
    inc = na.get("incoming_bitrate")
    checks.append(Check("Входящий поток регистратора", OK if inc and inc >= total_mbps else (FAIL if inc else CHECK),
                        f"{_fmt(inc, 'Мбит/с')} ≥ {_fmt(total_mbps, 'Мбит/с')} от камер" if inc else
                        f"нужно ≥ {_fmt(total_mbps, 'Мбит/с')}, у регистратора не указано — уточните"))

    # --- источник PoE
    if sw is None:
        poe_ports = na.get("poe_ports") or 0
        budget = na.get("poe_budget")
        checks.append(Check("Порты PoE", OK, f"у регистратора {int(poe_ports)} PoE-портов — коммутатор не нужен"))
        checks.append(Check("Бюджет PoE", OK if budget and budget >= need_poe_w else CHECK,
                            f"{_fmt(budget, 'Вт')} ≥ {_fmt(need_poe_w, 'Вт')}" if budget else
                            f"нужно ≥ {_fmt(need_poe_w, 'Вт')} ({N} × {_fmt(power_w, 'Вт')}{' — типовая оценка' if power_est else ''} + 20 %); бюджет у регистратора не указан — уточните"))
    else:
        chosen["switch"] = (sw[0], sw[1], 1)
        sa = sw[1].attrs
        bud = sa.get("poe_budget")
        checks.append(Check("Порты PoE коммутатора", OK if (sa.get("poe_ports") or 0) >= N else FAIL,
                            f"{int(sa.get('poe_ports') or 0)} PoE-портов {'≥' if (sa.get('poe_ports') or 0) >= N else '<'} {N} камер"))
        checks.append(Check("Бюджет PoE", (OK if bud >= need_poe_w else FAIL) if bud else CHECK,
                            (f"{_fmt(bud, 'Вт')} ≥ {_fmt(need_poe_w, 'Вт')} нужно камерам "
                             f"({N} × {_fmt(power_w, 'Вт')}{' — типовая оценка' if power_est else ''} + 20 % запаса)") if bud else
                            f"нужно ≥ {_fmt(need_poe_w, 'Вт')}; бюджет у коммутатора не указан — уточните"))
        sp = max(sa.get("uplink_speed") or 0, sa.get("port_speed_max") or 0)
        if total_mbps > 90:
            checks.append(Check("Uplink к регистратору", OK if sp >= 1000 else (FAIL if sp else CHECK),
                                f"суммарный поток {_fmt(total_mbps, 'Мбит/с')} — нужен гигабитный порт" +
                                ("" if sp >= 1000 else (": у коммутатора только 100 Мбит/с" if sp else ", скорость не указана — уточните"))))
        else:
            checks.append(Check("Uplink к регистратору", OK, f"суммарный поток {_fmt(total_mbps, 'Мбит/с')} — хватает и 100 Мбит/с"))

    # --- диски
    _, _, dpid, disk, k = dconf
    bays = int(na.get("hdd_bays") or 1)
    max_tb = na.get("hdd_max_capacity")
    chosen["hdd"] = (dpid, disk, k)
    # замены диска — только те, что помещаются в этот регистратор с нужным объёмом
    fit = []
    for sc_, price, pid, it, cap in disk_pool:
        kk = max(1, math.ceil(need_tb * 1000 / cap))
        if pid != dpid and kk <= bays and not (max_tb and cap > max_tb + 1e-6):
            fit.append((sc_ > 0, price * kk, pid, it))
    alts["hdd"] = [(pid, it) for _, _, pid, it in sorted(fit, key=lambda x: (x[0], x[1]))[:6]]
    cap_tb = (disk.attrs.get("capacity") or 0) / 1000
    checks.append(Check("Объём архива", OK if cap_tb * k >= need_tb else FAIL,
                        f"{k} × {_fmt(cap_tb, 'ТБ')} ≥ {_fmt(need_tb, 'ТБ')} нужно на {req.days} дн. "
                        f"({N} камер × {_fmt(per_cam, 'Мбит/с')} — типовой поток)"))
    checks.append(Check("Диски в регистраторе", OK if na.get("hdd_bays") else CHECK,
                        f"{k} из {bays} отсеков" + ("" if na.get("hdd_bays") else " (число отсеков не указано — уточните)") +
                        (f", до {_fmt(max_tb / 1000, 'ТБ')} на диск" if max_tb else "")))
    sc = disk.attrs.get("surveillance_class")
    checks.append(Check("Диск для видеонаблюдения", OK if sc else CHECK,
                        "серия для записи 24/7" if sc else
                        ("диск для ПК, не рассчитан на запись 24/7 — лучше взять серию для видеонаблюдения" if sc is False
                         else "серия для видеонаблюдения не указана — уточните")))

    # --- кабель: медь, категория ≥ 5e, метраж с запасом. Часть магазинов продаёт витую пару метражом —
    #     цена до 300 ₽ при длине бухты ≥ 100 м — это цена за метр
    need_m = N * req.trace_m * CABLE_RESERVE
    cables = []
    for pid, it in P.pool("cable.twisted_pair"):
        a = it.attrs
        if a.get("conductor") == "cca":
            continue
        price = P.price(it)
        per_m = price < 300
        pack = a.get("pack_length") or 305.0
        qty = math.ceil(need_m) if per_m else max(1, math.ceil(need_m / pack))
        cables.append((a.get("conductor") is None, price * qty, pid, it, qty, per_m))
    cables.sort(key=lambda x: (x[0], x[1]))
    alts["cable"] = [(pid, it) for _, _, pid, it, _, _ in cables[:6]]
    cb = fixed("cable", "cable.twisted_pair")
    if cb:
        pm = P.price(cb[1]) < 300
        cables.insert(0, (False, 0, cb[0], cb[1], math.ceil(need_m) if pm else
                          max(1, math.ceil(need_m / (cb[1].attrs.get("pack_length") or 305))), pm))
    if cables:
        _, _, cpid, cable, qty, per_m = cables[0]
        chosen["cable"] = (cpid, cable, qty)
        units["cable"] = "м" if per_m else "бухт"
        cond = cable.attrs.get("conductor")
        checks.append(Check("Кабель для PoE", OK if cond == "cu" else CHECK,
                            "медная жила" if cond == "cu" else "материал жилы не указан — для PoE нужна медь, уточните"))
        pack = cable.attrs.get("pack_length") or 305
        checks.append(Check("Метраж", OK,
                            (f"{qty} м" if per_m else f"{qty} × {_fmt(pack, 'м')}") +
                            f" ≥ {_fmt(need_m, 'м')} ({N} × {_fmt(req.trace_m, 'м')} + 10 %)"))
    else:
        checks.append(Check("Кабель", CHECK, "медной витой пары со свежей ценой не нашлось"))
    return _result(req, P, chosen, alts, checks, shop, units=units, total_mbps=total_mbps, need_tb=need_tb,
                   need_poe_w=need_poe_w, per_cam=per_cam, power_w=power_w, power_est=power_est, need_m=need_m)


def _result(req: KitRequest, P: Picker, chosen, alts, checks, shop, units=None, **calc) -> dict:
    lines, total = [], 0.0
    order = ["camera", "nvr", "switch", "hdd", "cable"]
    for role in order:
        if role not in chosen:
            continue
        pid, it, qty = chosen[role]
        o = _offer(it)
        unit = P.price(it)
        url = next((x.url for x in it.offers if x.supplier == P.supplier(it) and x.url), o.url if o else None)
        lines.append({"role": role, "role_ru": ROLE_RU[role], "id": pid, "title": it.title, "brand": it.brand,
                      "qty": qty, "unit": (units or {}).get(role, "шт"), "unit_price": unit, "sum": unit * qty, "supplier": P.supplier(it), "url": url,
                      "alternatives": [{"id": a_pid, "title": a.title, "price": P.price(a), "supplier": P.supplier(a)}
                                       for a_pid, a in alts.get(role, []) if a_pid != pid][:5]})
        total += unit * qty
    if req.budget:
        checks.append(Check("Бюджет", OK if total <= req.budget else FAIL,
                            f"{_fmt(total, '₽')} {'≤' if total <= req.budget else '>'} {_fmt(req.budget, '₽')}"
                            + ("" if total <= req.budget else " — снизьте разрешение или число камер")))
    required = {"camera", "nvr", "hdd", "cable"}
    complete = required <= set(chosen) and not any(c.status == FAIL and c.name in ("Регистратор", "Камеры") for c in checks)
    return {"request": asdict(req), "items": lines, "total": round(total, 2),
            "shops": sorted({l["supplier"] for l in lines}),
            "checks": [asdict(c) for c in checks], "complete": complete,
            "summary": {"ok": sum(c.status == OK for c in checks), "check": sum(c.status == CHECK for c in checks),
                        "fail": sum(c.status == FAIL for c in checks)},
            "calc": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in calc.items()}, "note": None}
