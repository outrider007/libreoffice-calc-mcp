from __future__ import annotations

import json
import re

import uno  # noqa: F401  (makes com.sun.star importable)
from com.sun.star.lang import Locale

from . import cells
from .bridge import pv
from .errors import CalcError
from .i18n import t
from .sheets import MAX_ROW, Area, area_name, cell_name, get_range, is_editing, used_area

PAGE_CELLS = 5000
PAGE_CHARS = 90_000


def clip(doc, a: Area) -> Area:
    """Whole columns and rows, cut to the used part of the sheet."""
    u = used_area(doc, a.sheet)
    return Area(a.sheet, a.c0, a.r0, max(a.c0, min(a.c1, u.c1)), max(a.r0, min(a.r1, u.r1)))


def notes(doc, a: Area, shield) -> dict[str, str]:
    out, ann = {}, doc.Sheets.getByIndex(a.sheet).Annotations
    for i in range(ann.Count):
        n = ann.getByIndex(i)
        p = n.Position
        if a.has(p.Column, p.Row) and not shield.is_protected(a.sheet, p.Column, p.Row):
            out[cell_name(p.Column, p.Row)] = n.String
    return out


def _colour(v: int) -> str | None:
    return None if v < 0 else f"#{v:06X}"


def _visible(a: Area, shield) -> str:
    if not shield.touches(a):
        return cell_name(a.c0, a.r0) + ("" if a.size == 1 else ":" + cell_name(a.c1, a.r1))
    return ";".join(cell_name(c, r) for r in range(a.r0, a.r1 + 1) for c in range(a.c0, a.c1 + 1) if not shield.is_protected(a.sheet, c, r))


def _public(g, sheet: int, shield) -> str:
    """The addresses of a format group without private cells: a number format or a style can hold a value too."""
    found = (_visible(Area(sheet, x.StartColumn, x.StartRow, x.EndColumn, x.EndRow), shield) for x in g.RangeAddresses)
    return ";".join(x for x in found if x)


def formats(doc, a: Area, shield) -> list[dict]:
    out, groups = [], get_range(doc, a).getUniqueCellFormatRanges()
    for i in range(min(groups.Count, 100)):
        g = groups.getByIndex(i)
        where = _public(g, a.sheet, shield)
        if not where:
            continue
        d = {"cells": where[:300], "number_format": doc.NumberFormats.getByKey(g.NumberFormat).FormatString}
        if g.CellStyle != "Default":
            d["style"] = g.CellStyle
        if g.CharWeight >= 150:
            d["bold"] = True
        if g.CharPosture.value == "ITALIC":
            d["italic"] = True
        if c := _colour(g.CharColor):
            d["color"] = c
        if c := _colour(g.CellBackColor):
            d["background"] = c
        if g.HoriJustify.value != "STANDARD":
            d["align"] = g.HoriJustify.value.lower()
        d["font"] = f"{g.CharFontName} {g.CharHeight:g}"
        out.append(d)
    return out


def sizes(doc, a: Area) -> tuple[dict, dict]:
    """Row heights and column widths, neighbours of the same size together; only the beginning of a long range."""
    rng = get_range(doc, a)

    def group(sizes: list, name) -> dict:
        out, start = {}, 0
        for i in range(1, len(sizes) + 1):
            if i == len(sizes) or sizes[i] != sizes[start]:
                out[name(start) + ("" if i - 1 == start else ":" + name(i - 1))] = sizes[start] / 100
                start = i
        return out
    return (group([rng.Rows.getByIndex(i).Height for i in range(min(a.rows, 200))], lambda i: str(a.r0 + i + 1)),
            group([rng.Columns.getByIndex(i).Width for i in range(min(a.cols, 100))], lambda i: cell_name(a.c0 + i, 0)[:-1]))


# com.sun.star.sheet.ConditionFormatOperator, by number
CONDITIONS = ("=", "<", ">", "<=", ">=", "!=", "between", "not between", "duplicate", "unique", "top", "bottom", "top percent",
              "bottom percent", "above average", "below average", "above or equal average", "below or equal average", "error",
              "no error", "begins with", "ends with", "contains", "does not contain", "formula")
OUR_SCALE = re.compile(r"\+\s*\d+/(?:5|10|11|21)\*\(MAX\(")          # see format._scale; 10 was used by older versions


def _look(doc, style: str) -> dict:
    """What a rule changes on a cell."""
    family = doc.StyleFamilies.getByName("CellStyles")
    if not family.hasByName(style):
        return {"style": style}
    s = family.getByName(style)
    own = {n for n, state in zip(LOOKS, s.getPropertyStates(LOOKS)) if state.value == "DIRECT_VALUE"}
    d = {} if style.startswith("Claude ") else {"style": style}
    if "CellBackColor" in own and (c := _colour(s.CellBackColor)):
        d["background"] = c
    if "CharColor" in own and (c := _colour(s.CharColor)):
        d["color"] = c
    if "CharWeight" in own and s.CharWeight >= 150:
        d["bold"] = True
    if "CharPosture" in own and s.CharPosture.value == "ITALIC":
        d["italic"] = True
    return d


LOOKS = ("CellBackColor", "CharColor", "CharPosture", "CharWeight")          # sorted, as getPropertyStates wants them


def _rule(doc, e, private: bool) -> dict:
    has = e.PropertySetInfo.hasPropertyByName          # e.Type is wrong for colour scales: 5 instead of 1
    if has("ColorScaleEntries"):
        return {"scale": [_colour(x.getColor() & 0xFFFFFF) for x in e.ColorScaleEntries]}
    if has("DataBarEntries"):
        return {"bars": _colour(e.Color & 0xFFFFFF)}
    if has("IconSetEntries"):
        return {"icons": len(e.IconSetEntries)}
    if not has("Operator"):
        return {"when": "date"} | (_look(doc, e.StyleName) if has("StyleName") else {})
    op = CONDITIONS[e.Operator] if 0 <= e.Operator < len(CONDITIONS) else "other"
    d = {"when": op}
    for key, f in (("value", e.Formula1), ("value2", e.Formula2)):
        if f and (key == "value" or "between" in op):
            d[key] = "•••" if private else f[:300]
    return d | _look(doc, e.StyleName)


def _as_given(shades: list) -> list:
    """The two or three colours a scale was made from."""
    if len(shades) % 2 == 0 or None in shades:
        return shades
    low, middle, high = shades[0], shades[len(shades) // 2], shades[-1]
    even = "#" + "".join(f"{round((int(low[i:i + 2], 16) + int(high[i:i + 2], 16)) / 2):02X}" for i in (1, 3, 5))
    return [low, high] if middle == even else [low, middle, high]


def conditional(doc, a: Area, shield) -> list[dict]:
    """Conditional formatting that reaches into the area. A rule that also covers private cells keeps its numbers to itself."""
    out = []
    for f in doc.Sheets.getByIndex(a.sheet).ConditionalFormats.ConditionalFormats:
        areas = [Area(a.sheet, x.StartColumn, x.StartRow, x.EndColumn, x.EndRow) for x in f.Range.RangeAddresses]
        common = [x for x in (Area(a.sheet, max(x.c0, a.c0), max(x.r0, a.r0), min(x.c1, a.c1), min(x.r1, a.r1)) for x in areas)
                  if x.c0 <= x.c1 and x.r0 <= x.r1]
        private = any(shield.touches(x) for x in areas)
        # going cell by cell can take long, so with private cells only the part that was asked for
        where = ";".join(filter(None, (_visible(x, shield) for x in (common if private else areas))))
        if not common or not where:
            continue
        entries = [f.getByIndex(i) for i in range(min(f.Count, 50))]
        ours = [e for e in entries if e.PropertySetInfo.hasPropertyByName("Formula1") and OUR_SCALE.search(e.Formula1)]
        rules = [_rule(doc, e, private) for e in entries if e not in ours]
        if ours:                                       # one colour scale, written as rules from the highest
            rules.insert(0, {"scale": _as_given([_look(doc, e.StyleName).get("background") for e in reversed(ours)]), "shades": len(ours)})
        out.append({"cells": where[:300], "rules": rules})
        if len(out) == 50:
            break
    return out


def read(doc, area: Area, shield, show: str) -> dict:
    a = clip(doc, area)
    rows = min(a.rows, max(1, PAGE_CELLS // a.cols))
    page = Area(a.sheet, a.c0, a.r0, a.c1, a.r0 + rows - 1)
    seen = cells.look(doc, page, shield, text=show == "text")
    data = cells.values(seen)
    while len(data) > 1 and len(json.dumps(data, ensure_ascii=False, default=str)) > PAGE_CHARS:
        data = data[:max(1, len(data) // 2)]
    page = Area(a.sheet, a.c0, a.r0, a.c1, a.r0 + len(data) - 1)
    out = {"range": area_name(doc, page), "rows": data}
    if show == "formulas":
        out["formulas"] = cells.formulas(doc, page, seen[:len(data)])
    if show == "format":
        out["formats"] = formats(doc, page, shield)
        if not shield.touches(page):                     # an automatic size would tell how long a private value is
            out["row_heights_mm"], out["column_widths_mm"] = sizes(doc, page)
        if c := conditional(doc, page, shield):
            out["conditional"] = c
    if p := cells.problems(page, seen[:len(data)]):
        out["formula_errors"] = dict(list(p.items())[:50])
    if n := notes(doc, page, shield):
        out["notes"] = n
    if page.r1 < a.r1:
        out["next_page"] = area_name(doc, Area(a.sheet, a.c0, page.r1 + 1, a.c1, a.r1))
    return out


def find(doc, shield, query: str, where: str, only: Area | None, regex: bool) -> dict:
    if where not in ("values", "formulas", "notes", "errors"):
        raise CalcError("bad_choice", name="where", choices="values, formulas, notes, errors")
    if regex and re.search(r"\([^()]*[+*{][^()]*\)[+*{]", query):      # can run for hours on a short text
        raise CalcError("bad_regex", why="nested repetition")
    try:
        rx = re.compile(query if regex else re.escape(query), re.I)
    except re.error as e:
        raise CalcError("bad_regex", why=str(e))
    hits, limit = [], 200
    sheets = [only.sheet] if only else [i for i in range(doc.Sheets.Count) if i not in shield.sheets_hidden]
    for s in sheets:
        full = clip(doc, only) if only else used_area(doc, s)
        if where == "notes":
            hits += [{"cell": area_name(doc, Area(s, 0, 0, 0, 0)).rsplit("!", 1)[0] + "!" + k, "note": v}
                     for k, v in notes(doc, full, shield).items() if rx.search(v)]
            continue
        step = max(1, 50_000 // full.cols)
        for r0 in range(full.r0, full.r1 + 1, step):
            part = Area(s, full.c0, r0, full.c1, min(full.r1, r0 + step - 1, MAX_ROW))
            rows = cells.look(doc, part, shield)
            bad = cells.problems(part, rows) if where == "errors" else {}
            for r, line in enumerate(rows):
                for c, cell in enumerate(line):
                    if where == "errors":
                        ok = cell_name(part.c0 + c, part.r0 + r) in bad and rx.search(str(cell.value))
                    else:
                        text = cell.formula if where == "formulas" else cell.value
                        ok = text not in (None, "") and rx.search(str(text))
                    if ok:
                        one = Area(s, part.c0 + c, part.r0 + r, part.c0 + c, part.r0 + r)
                        hit = {"cell": area_name(doc, one), "value": cell.value}
                        if cell.formula:
                            hit["formula"] = cell.formula
                        hits.append(hit)
                        if len(hits) >= limit:
                            return {"found": hits, "more": True}
    return {"found": hits}




def _locale(link) -> Locale:
    """The language of numbers in this office."""
    p = link.create("com.sun.star.configuration.ConfigurationProvider")
    get = p.createInstanceWithArguments("com.sun.star.configuration.ConfigurationAccess", (pv("nodepath", "/org.openoffice.Setup/L10N"),))
    name = get.getByName("ooSetupSystemLocale") or get.getByName("ooLocale") or "en-US"
    language, _, country = name.partition("-")
    return Locale(language, country, "")


def goal_seek(link, doc, shield, f: Area, target: float, x: Area) -> dict:
    if f.size != 1 or x.size != 1:
        raise CalcError("one_cell")
    if shield.touches(f) or shield.touches(x):
        raise CalcError("privacy_goal")              # trying targets would tell the hidden number
    if is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    formula, start = cells.raw(doc, f)[0][0], cells.raw(doc, x)[0][0]
    if not formula.formula or start.formula or isinstance(start.value, str) and start.value:
        raise CalcError("goal_cells")
    at = [get_range(doc, a).getCellByPosition(0, 0).CellAddress for a in (f, x)]
    number = repr(int(target) if target == int(target) and abs(target) < 1e15 else float(target))
    point = link.create("com.sun.star.i18n.LocaleData").getLocaleItem(_locale(link)).decimalSeparator
    r = link.main(lambda: doc.seekGoal(*at, number.replace(".", point)))         # read the way the user would type it
    if not abs(r.Divergence) <= 1e-6 * max(1, abs(target)):
        return {"found": False, "note": t("goal_none")}
    return {"found": True, "changing_cell": area_name(doc, x), "now": start.value, "needed": r.Result}
