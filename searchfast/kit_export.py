"""Смета комплекта в Excel: лист «Смета» (позиции, цены, поставщики, итог) и лист «Проверки»."""

from __future__ import annotations

import io
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

BLUE = "0A8FE6"
STATUS_RU = {"ok": "выполнено", "check": "уточнить", "fail": "не выполнено"}
STATUS_FILL = {"ok": "E3F5EA", "check": "FFF3DC", "fail": "FBE3E1"}


def cameras_ru(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} камера"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} камеры"
    return f"{n} камер"


def kit_title(kit: dict) -> str:
    r = kit["request"]
    return (f"Видеонаблюдение: {cameras_ru(r['cameras'])}, "
            f"{'улица' if r['outdoor'] else 'помещение'}, от {r['resolution']:g} Мп, архив {r['days']} дн.")


def kit_xlsx(kit: dict) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Смета"
    thin = Side(style="thin", color="D3DAD9")
    border = Border(bottom=thin)
    ws["A1"] = "Смета: " + kit_title(kit)
    ws["A1"].font = Font(size=14, bold=True)
    ws["A2"] = (f"Составлено SearchFast {datetime.now():%d.%m.%Y}. Цены и наличие у поставщиков Симферополя "
                "на дату проверки; перед закупкой подтвердите у поставщика.")
    ws["A2"].font = Font(size=9, color="566574")
    head = ["№", "Позиция", "Наименование", "Кол-во", "Ед.", "Цена, ₽", "Сумма, ₽", "Поставщик", "Ссылка"]
    ws.append([])
    ws.append(head)
    for c in ws[4]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=BLUE)
        c.alignment = Alignment(vertical="center")
    for i, l in enumerate(kit["items"], 1):
        ws.append([i, l["role_ru"], l["title"], l["qty"], l.get("unit", "шт"), round(l["unit_price"], 2),
                   round(l["sum"], 2), l["supplier"], l.get("url") or ""])
        row = ws.max_row
        for c in ws[row]:
            c.border = border
            c.alignment = Alignment(vertical="top", wrap_text=True)
        if l.get("url"):
            ws.cell(row, 9).hyperlink = l["url"]
            ws.cell(row, 9).value = "открыть"
            ws.cell(row, 9).font = Font(color=BLUE, underline="single")
    ws.append([])
    ws.append(["", "", "Итого", "", "", "", round(kit["total"], 2)])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True, size=12)
    if kit["request"].get("budget"):
        ws.append(["", "", "Бюджет", "", "", "", kit["request"]["budget"]])
    for col in ("F", "G"):
        for cell in ws[col][4:]:
            cell.number_format = '#,##0" ₽"'
    for col, w in zip("ABCDEFGHI", (5, 18, 58, 8, 7, 12, 13, 18, 10)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A5"

    cs = wb.create_sheet("Проверки")
    cs.append(["Проверка", "Результат", "Подробно"])
    for c in cs[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=BLUE)
    for ch in kit["checks"]:
        cs.append([ch["name"], STATUS_RU[ch["status"]], ch["detail"]])
        for c in cs[cs.max_row]:
            c.fill = PatternFill("solid", fgColor=STATUS_FILL[ch["status"]])
            c.alignment = Alignment(vertical="top", wrap_text=True)
    calc = kit.get("calc") or {}
    cs.append([])
    cs.append(["Расчёт", "", f"поток {calc.get('per_cam', '—')} Мбит/с на камеру, всего {calc.get('total_mbps', '—')} Мбит/с; "
                              f"архив {calc.get('need_tb', '—')} ТБ; PoE {calc.get('need_poe_w', '—')} Вт; кабель {calc.get('need_m', '—')} м"])
    for col, w in zip("ABC", (30, 14, 90)):
        cs.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
