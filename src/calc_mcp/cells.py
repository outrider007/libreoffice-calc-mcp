"""Reading cells in bulk. Every value Claude gets passes through `look`, and so through the shield."""
from __future__ import annotations

import dataclasses
import datetime as dt

import uno

from .sheets import Area, area_name, cell_name, get_range

F_VALUE, F_DATE, F_STRING, F_FORMULA = 1, 2, 4, 16
FORMULA_ERROR = 4
HIDDEN = "•••"
LINE_KEY = "if_you_use_the_selection_begin_your_reply_with_this_line"


@dataclasses.dataclass
class Cell:
    value: object = ""
    formula: str | None = None
    masked: bool = False


def _null_date(doc) -> dt.datetime:
    n = doc.NullDate
    return dt.datetime(n.Year, n.Month, n.Day)


def serial_to_iso(doc, v: float):
    """The date as text; a number outside the years 1 to 9999 (a typing mistake in a date column) stays a number."""
    try:
        d = _null_date(doc) + dt.timedelta(days=v)
        d = (d + dt.timedelta(microseconds=500000)).replace(microsecond=0)
    except OverflowError:
        return v
    if v == int(v):
        return d.date().isoformat()
    return d.time().isoformat() if 0 <= v < 1 else d.isoformat(" ")


def _tidy(v):
    if isinstance(v, float) and v == int(v) and abs(v) < 1e15:
        return int(v)
    return v


def raw(doc, a: Area) -> list[list[Cell]]:
    """Real contents, for the history and for comparing. Never send this to Claude."""
    rng = get_range(doc, a)
    data, forms = rng.getDataArray(), rng.getFormulaArray()
    out = [[Cell(_tidy(v)) for v in line] for line in data]
    for r, line in enumerate(forms):
        for c, f in enumerate(line):
            if f.startswith("=") or f.startswith("{="):
                out[r][c].formula = f
    for ra in rng.queryContentCells(F_STRING).RangeAddresses:      # text that merely looks like a formula
        for r in range(ra.StartRow, ra.EndRow + 1):
            for c in range(ra.StartColumn, ra.EndColumn + 1):
                out[r - a.r0][c - a.c0].formula = None
    for ra in rng.queryContentCells(F_DATE).RangeAddresses:
        for r in range(ra.StartRow, ra.EndRow + 1):
            for c in range(ra.StartColumn, ra.EndColumn + 1):
                cell = out[r - a.r0][c - a.c0]
                if isinstance(cell.value, (int, float)):
                    cell.value = serial_to_iso(doc, cell.value)
    for ra in rng.queryFormulaCells(FORMULA_ERROR).RangeAddresses:
        for r in range(ra.StartRow, ra.EndRow + 1):
            for c in range(ra.StartColumn, ra.EndColumn + 1):
                cell = out[r - a.r0][c - a.c0]
                one = rng.getCellByPosition(c - a.c0, r - a.r0)
                cell.value = f"{one.String} (err {one.getError()})"
    return out


def look(doc, a: Area, shield, text: bool = False) -> list[list[Cell]]:
    """What Claude may see of an area. `text` gives cells as displayed instead of plain values."""
    rows = shield.mask(a, raw(doc, a))
    if text:
        rng = get_range(doc, a)
        for r, line in enumerate(rows):
            for c, cell in enumerate(line):
                if cell.value != "" and not cell.masked:
                    cell.value = rng.getCellByPosition(c, r).String
    return rows


def values(rows: list[list[Cell]]) -> list[list]:
    return [[None if c.value == "" else c.value for c in line] for line in rows]


def formulas(doc, a: Area, rows: list[list[Cell]]) -> dict[str, str]:
    return {cell_name(a.c0 + c, a.r0 + r): x.formula
            for r, line in enumerate(rows) for c, x in enumerate(line) if x.formula}


def problems(a: Area, rows: list[list[Cell]]) -> dict[str, str]:
    return {cell_name(a.c0 + c, a.r0 + r): x.value for r, line in enumerate(rows) for c, x in enumerate(line)
            if x.formula and not x.masked and isinstance(x.value, str) and "(err " in x.value}


def selection_line(doc, areas: list[Area], shield) -> str:
    """The ready-made 'Selected: ...' line that Claude repeats in the chat."""
    from .i18n import t
    if not areas:
        return t("selected_none")
    names, bits, total, cut = [], [], sum(a.size for a in areas), len(areas) > 4
    for a in areas[:4]:
        names.append(area_name(doc, a))
        if len(bits) < 6:
            part = Area(a.sheet, a.c0, a.r0, min(a.c1, a.c0 + 5), min(a.r1, a.r0 + 5))
            cut = cut or part.size < a.size
            for line in look(doc, part, shield, text=True):
                words = " | ".join(str(c.value) if len(str(c.value)) <= 30 else str(c.value)[:30] + "…" for c in line)
                if any(c.value != "" for c in line):
                    if len(bits) < 6:
                        bits.append(words)
                    else:
                        cut = True
        else:
            cut = True
    if len(areas) > 4:
        names.append("…")
    if cut and bits:                          # never let a part pass for the whole
        bits.append("…" if total > 36 else t("selected_more", count=total))
    what = "; ".join(bits) if bits else t("empty")
    size = f"{areas[0].rows}×{areas[0].cols}, " if len(areas) == 1 and total > 36 else ""
    return t("selected", where="; ".join(names), what=size + what)
