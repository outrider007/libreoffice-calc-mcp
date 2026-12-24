"""Looks: fonts, colours, number formats, borders, styles, conditional formatting, validation, sizes."""
from __future__ import annotations

import datetime as dt
import hashlib
import re

import uno
import unohelper
from com.sun.star.lang import Locale
from com.sun.star.sheet import XDataBarEntry
from com.sun.star.sheet.ConditionEntryType import DATABAR
from com.sun.star.sheet.DataBarEntryType import DATABAR_AUTO as AUTO
from com.sun.star.table import BorderLine2

from .bridge import pv
from .errors import CalcError
from .formulas import parse
from .i18n import t
from .sheets import Area, cell_name, get_range, is_editing
from .write import reaches_outside

ALIGN = {"left": "LEFT", "center": "CENTER", "right": "RIGHT", "justify": "BLOCK", "default": "STANDARD"}
VALIGN = {"top": 1, "middle": 2, "bottom": 3, "default": 0}
OPERATORS = {"=": "EQUAL", "!=": "NOT_EQUAL", ">": "GREATER", ">=": "GREATER_EQUAL", "<": "LESS", "<=": "LESS_EQUAL",
             "between": "BETWEEN", "not between": "NOT_BETWEEN", "formula": "FORMULA"}
KINDS = {"list": "LIST", "range": "LIST", "whole": "WHOLE", "decimal": "DECIMAL", "date": "DATE", "time": "TIME",
         "text_length": "TEXT_LEN", "formula": "CUSTOM", "any": "ANY"}
# Every shade reads the whole range for every cell on the screen, and the user waits for it after each edit there: about
# 0.4 s with 1000 cells and 21 shades, 3 s with 10 000. Odd numbers, so that the middle colour is one of the shades.
SHADES = ((1000, 21), (3000, 11), (10_000, 5))
SCALE_CELLS = SHADES[-1][0]


def colour(v) -> int:
    if v in (None, "", "none", "auto"):
        return -1
    if isinstance(v, str) and re.fullmatch(r"#?[0-9A-Fa-f]{6}", v):
        return int(v.lstrip("#"), 16)
    raise CalcError("bad_format", what=f"color {v!r} (use #RRGGBB)")


def number_format(doc, code: str) -> int:
    """The code is English; the format itself follows the user's locale, so 0.5 shows as 50,0% in a Czech office."""
    f, us, own = doc.NumberFormats, Locale("en", "US", ""), Locale()
    try:
        key = f.queryKey(code, us, False)
        if key == -1:
            key = f.addNew(code, us)
        return f.getFormatForLocale(key, own) if key < 10000 and f.getFormatForLocale(key, own) != key else _converted(f, code, us, own)
    except Exception:
        raise CalcError("bad_format", what=f"number_format {code!r}") from None


def _converted(f, code: str, us, own) -> int:
    try:
        return f.addNewConverted(code, us, own)
    except Exception:                    # it exists already: find it by its local spelling
        probe = f.getByKey(f.queryKey(code, us, False)).FormatString
        for key in f.queryKeys(0, own, False):
            if f.getByKey(key).FormatString in (code, probe):
                return key
        return f.queryKey(code, us, False)


def _one_of(table: dict, name: str, value):
    if value not in table:
        raise CalcError("bad_choice", name=name, choices=", ".join(map(str, table)))
    return table[value]


def _is(name: str, value, kind):
    if not isinstance(value, kind) or (kind is not bool and isinstance(value, bool)):
        raise CalcError("bad_format", what=f"{name}: {value!r}")
    return value


def properties(doc, wanted: dict) -> list[tuple[str, object]]:
    """The friendly names used by the tool, turned into UNO properties. Everything is checked before anything changes."""
    out = []
    for name, v in wanted.items():
        if name == "bold":
            out.append(("CharWeight", 150.0 if _is(name, v, bool) else 100.0))
        elif name == "italic":
            out.append(("CharPosture", uno.Enum("com.sun.star.awt.FontSlant", "ITALIC" if _is(name, v, bool) else "NONE")))
        elif name == "underline":
            out.append(("CharUnderline", 1 if _is(name, v, bool) else 0))
        elif name == "strikethrough":
            out.append(("CharStrikeout", 1 if _is(name, v, bool) else 0))
        elif name == "font":
            out.append(("CharFontName", _is(name, v, str)))
        elif name == "size":
            out.append(("CharHeight", float(_is(name, v, (int, float)))))
        elif name == "color":
            out.append(("CharColor", colour(v)))
        elif name == "background":
            out.append(("CellBackColor", colour(v)))
        elif name == "number_format":
            out.append(("NumberFormat", number_format(doc, _is(name, v, str))))
        elif name == "align":
            out.append(("HoriJustify", uno.Enum("com.sun.star.table.CellHoriJustify", _one_of(ALIGN, name, v))))
        elif name == "valign":
            out.append(("VertJustify", _one_of(VALIGN, name, v)))
        elif name == "wrap":
            out.append(("IsTextWrapped", _is(name, v, bool)))
        elif name == "indent":
            out.append(("ParaIndent", int(_is(name, v, (int, float)) * 100)))
        elif name == "rotate":
            out.append(("RotateAngle", int(_is(name, v, (int, float)) * 100)))
        elif name == "locked":
            out.append(("CellProtection", _is(name, v, bool)))
        elif name == "style":
            if not doc.StyleFamilies.getByName("CellStyles").hasByName(v):
                raise CalcError("no_style", name=v, names=", ".join(doc.StyleFamilies.getByName("CellStyles").ElementNames[:40]))
            out.insert(0, ("CellStyle", v))
        else:
            raise CalcError("bad_format", what=name)
    return out


def _borders(rng, spec):
    """'all', 'outline', 'none' or {"edges": ..., "color": "#...", "width": points}"""
    if isinstance(spec, str):
        spec = {"edges": spec}
    _is("border", spec, dict)
    edges = _one_of({k: k for k in ("all", "outline", "none", "top", "bottom", "left", "right")}, "border", spec.get("edges", "all"))
    line, empty = BorderLine2(), BorderLine2()
    line.Color = max(0, colour(spec.get("color", "#000000")))
    line.LineWidth = line.OuterLineWidth = max(1, int(float(spec.get("width", 0.75)) * 35.28))
    if edges in ("all", "none"):
        use = line if edges == "all" else empty
        for side in ("TopBorder2", "BottomBorder2", "LeftBorder2", "RightBorder2"):
            rng.setPropertyValue(side, use)
        return
    b = rng.TableBorder2
    sides = ("Top", "Bottom", "Left", "Right") if edges == "outline" else (edges.capitalize(),)
    for side in ("Top", "Bottom", "Left", "Right", "Horizontal", "Vertical"):
        setattr(b, f"Is{side}LineValid", side in sides)
        if side in sides:
            setattr(b, f"{side}Line", line)
    rng.TableBorder2 = b


def _scale(rng, colours) -> list[dict]:
    """A colour scale as ordinary rules, one for each shade. A real one made through the API is empty and LibreOffice 26.8 crashes
    when it is filled; this one also survives in .xlsx and in Ctrl+Z."""
    if not isinstance(colours, list) or not 2 <= len(colours) <= 3 or any(colour(c) < 0 for c in colours):
        raise CalcError("bad_format", what=f"scale: {colours!r} (2 or 3 colors #RRGGBB, from the lowest value)")
    a = rng.RangeAddress
    size = (a.EndRow - a.StartRow + 1) * (a.EndColumn - a.StartColumn + 1)
    if size > SCALE_CELLS:
        raise CalcError("scale_limit", limit=SCALE_CELLS)
    steps = next(n for most, n in SHADES if size <= most)
    first, last = cell_name(a.StartColumn, a.StartRow), cell_name(a.EndColumn, a.EndRow)
    fixed = ":".join(re.sub(r"([A-Z]+)(\d+)", r"$\1$\2", x) for x in (first, last))
    rgb = [[c >> s & 255 for s in (16, 8, 0)] for c in map(colour, colours)]
    rules = []
    for i in reversed(range(steps)):
        at = i / (steps - 1) * (len(rgb) - 1)
        low, part = min(int(at), len(rgb) - 2), at - min(int(at), len(rgb) - 2)
        mix = "#" + "".join(f"{round(x + (y - x) * part):02X}" for x, y in zip(rgb[low], rgb[low + 1]))
        rules.append({"when": "formula", "format": {"background": mix},
                      "value": f"AND(ISNUMBER({first});{first}>=MIN({fixed})+{i}/{steps}*(MAX({fixed})-MIN({fixed})))"})
    return rules


class _Limit(unohelper.Base, XDataBarEntry):
    """The shortest and the longest bar: the lowest and the highest value."""

    def getType(self):
        return AUTO

    def getFormula(self):
        return ""

    def setType(self, _):
        pass

    def setFormula(self, _):
        pass


def _bars(doc, rng, value):
    """Data bars. Ctrl+Z knows only the harmless rule put there before, and takes the bars away with it."""
    a = rng.RangeAddress
    mine = [f for f in rng.Spreadsheet.ConditionalFormats.ConditionalFormats
            if [(x.StartColumn, x.StartRow, x.EndColumn, x.EndRow) for x in f.Range.RangeAddresses]
            == [(a.StartColumn, a.StartRow, a.EndColumn, a.EndRow)]]
    if len(mine) != 1:
        raise CalcError("bad_format", what="bars")
    n = mine[0].Count
    mine[0].createEntry(DATABAR, n)
    bar = mine[0].getByIndex(n)
    bar.DataBarEntries = (_Limit(), _Limit())
    bar.Color = colour(value)


def _conditions(doc, rng, rules: list[dict]):
    """[{"when": ">", "value": "100", "value2": .., "format": {...}}]; [] removes conditional formatting."""
    bars = [r["bars"] for r in rules if isinstance(r, dict) and set(r) == {"bars"}]
    if any(isinstance(r, dict) and "icons" in r for r in rules):
        raise CalcError("no_icons")
    if len(bars) > 1 or any(colour(b) < 0 for b in bars):
        raise CalcError("bad_format", what=f"bars: {bars!r} (one color #RRGGBB)")
    flat = []
    for r in rules:
        if isinstance(r, dict) and set(r) == {"scale"}:
            flat += _scale(rng, r["scale"])
        elif not (isinstance(r, dict) and set(r) == {"bars"}):
            flat.append(r)
    if bars and not flat:
        flat = [{"when": "formula", "value": "FALSE()", "style": "Default"}]
    _rules(doc, rng, flat)
    if bars:
        _bars(doc, rng, bars[0])


def _rules(doc, rng, rules: list[dict]):
    cond = rng.ConditionalFormat
    cond.clear()
    styles = doc.StyleFamilies.getByName("CellStyles")
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) - {"when", "value", "value2", "format", "style"}:
            raise CalcError("bad_format", what=f"conditional: {rule!r}")
        op = _one_of(OPERATORS, "when", rule.get("when", "formula"))
        formulas = [_operand(doc, rule.get(k, ""), "" if op == "FORMULA" else "any") for k in ("value", "value2")]
        if any(reaches_outside("=" + f) for f in formulas):
            raise CalcError("external_formula")
        name = rule.get("style")
        if not name:
            props = properties(doc, rule.get("format") or {})
            name = "Claude " + hashlib.sha256(repr(sorted((k, str(v)) for k, v in props)).encode()).hexdigest()[:8]
            if not styles.hasByName(name):
                style = doc.createInstance("com.sun.star.style.CellStyle")
                styles.insertByName(name, style)
                for k, v in props:
                    style.setPropertyValue(k, v)
        elif not styles.hasByName(name):
            raise CalcError("no_style", name=name, names=", ".join(styles.ElementNames[:40]))
        cond.addNew((pv("Operator", uno.Enum("com.sun.star.sheet.ConditionOperator", op)), pv("Formula1", formulas[0]),
                     pv("Formula2", formulas[1]), pv("StyleName", name),
                     pv("SourcePosition", rng.getCellByPosition(0, 0).CellAddress)))    # relative references count from here
    rng.ConditionalFormat = cond


PAGE = {"landscape", "fit_width", "fit_height", "header", "footer", "margins", "print_range", "repeat_rows", "gridlines", "center"}


def _page_text(doc, content, text: str):
    """{page} and {pages} become fields."""
    place = content.CenterText
    place.setString("")
    for part in re.split(r"(\{pages?\})", text):
        cursor = place.createTextCursor()
        cursor.gotoEnd(False)
        if part in ("{page}", "{pages}"):
            field = doc.createInstance("com.sun.star.text.TextField." + ("PageNumber" if part == "{page}" else "PageCount"))
            place.insertTextContent(cursor, field, False)
        elif part:
            place.insertString(cursor, part, False)


def page(doc, a: Area, spec: dict) -> dict:
    """How the sheet prints. Most of it belongs to a page style, which Ctrl+Z does not cover, so say what was there."""
    if not isinstance(spec, dict) or set(spec) - PAGE:
        raise CalcError("bad_format", what=f"page: {spec!r} (use {', '.join(sorted(PAGE))})")
    sheet = doc.Sheets.getByIndex(a.sheet)
    style = doc.StyleFamilies.getByName("PageStyles").getByName(sheet.PageStyle)
    todo, texts = [], {}
    for k, v in spec.items():
        if k == "landscape":
            sides = sorted((style.Width, style.Height), reverse=_is(k, v, bool))
            todo += [("IsLandscape", v), ("Width", sides[0]), ("Height", sides[1])]
        elif k in ("fit_width", "fit_height"):
            if not 0 <= _is(k, v, int) <= 1000:
                raise CalcError("bad_format", what=f"{k}: {v!r}")
        elif k in ("header", "footer"):
            texts[k.capitalize()] = _is(k, v, str)
        elif k == "margins":
            if not 0 <= _is(k, v, (int, float)) <= 100:
                raise CalcError("bad_format", what=f"margins: {v!r}")
            todo += [(side + "Margin", int(v * 100)) for side in ("Left", "Right", "Top", "Bottom")]
        elif k == "gridlines":
            todo.append(("PrintGrid", _is(k, v, bool)))
        elif k == "center":
            todo.append(("CenterHorizontally", _is(k, v, bool)))
        elif k == "print_range":
            _is(k, v, bool)
        elif k == "repeat_rows" and not 0 <= _is(k, v, int) <= 100:
            raise CalcError("bad_format", what=f"repeat_rows: {v!r}")
    if {"fit_width", "fit_height"} & set(spec):
        todo += [("ScaleToPagesX", spec.get("fit_width", 0)), ("ScaleToPagesY", spec.get("fit_height", 0))]
    before = {}
    for name, v in todo:
        before[name] = getattr(style, name)
        setattr(style, name, v)
    for part, text in texts.items():
        before[part] = getattr(style, f"RightPage{part}Content").CenterText.getString() if getattr(style, f"{part}IsOn") else None
        setattr(style, f"{part}IsOn", bool(text))
        if text:
            content = getattr(style, f"RightPage{part}Content")
            _page_text(doc, content, text)
            setattr(style, f"RightPage{part}Content", content)
    if "print_range" in spec:
        sheet.setPrintAreas((get_range(doc, a).RangeAddress,) if spec["print_range"] else ())
    if "repeat_rows" in spec:
        n = spec["repeat_rows"]
        if n:
            sheet.setTitleRows(get_range(doc, Area(a.sheet, 0, 0, 0, n - 1)).RangeAddress)
        sheet.setPrintTitleRows(bool(n))
    if not before:
        return {}
    others = [s.Name for i in range(doc.Sheets.Count) if i != a.sheet and (s := doc.Sheets.getByIndex(i)).PageStyle == style.Name]
    return {"page_before": before, "note": t("page_note"), **({"also_changed_for_sheets": others[:20]} if others else {})}


def _operand(doc, value, kind: str) -> str:
    """What to compare with, as a formula. An ISO date would otherwise be a subtraction (2026-12-01 = 2013) and a plain text
    an unknown name. kind: "" leaves everything as it is, "any" takes texts too, "date" and "time" only what they say."""
    text = str(value).strip()
    if not kind or text.startswith("=") or text == "":
        return text.removeprefix("=")
    if m := re.fullmatch(r"(\d{4}-\d\d-\d\d)?(?:(?<=\d)[ T](?=\d))?(?:(\d\d?):(\d\d)(?::(\d\d))?)?", text):
        try:
            day = dt.date.fromisoformat(m[1]) if m[1] else None
            clock = dt.time(*(int(x or 0) for x in m.groups()[1:])) if m[2] else None
        except ValueError:
            raise CalcError("bad_format", what=text) from None
        return "+".join(filter(None, (day and f"DATE({day.year};{day.month};{day.day})", clock and f"TIME({clock.hour};{clock.minute};{clock.second})")))
    if re.fullmatch(r"\d+\s*[./-]\s*\d+\s*[./-]\s*\d+\.?", text):
        raise CalcError("bad_format", what=f"{text} (use YYYY-MM-DD)")
    if text.upper() in ("TRUE", "FALSE"):
        return text.upper() + "()"
    if re.fullmatch(r'"(?:[^"]|"")*"', text):
        return text
    parsed = parse("=" + text, 0, doc.Sheets.ElementNames, frozenset())
    known = {n.lower() for names in (doc.NamedRanges, doc.DatabaseRanges, *(doc.Sheets.getByIndex(i).NamedRanges for i in range(doc.Sheets.Count)))
             for n in names.ElementNames}
    if any(n.rsplit(".", 1)[-1].lower() not in known and n.lower() not in known for n in parsed.names):
        if kind == "any" and re.fullmatch(r"[^\W\d][\w ]*", text):
            return f'"{text}"'
        raise CalcError("bad_format", what=f'{text} (a text needs quotes: "\\"{text}\\"", a formula begins with =)')
    return text


def _validation(doc, rng, spec: dict | None):
    """{"kind": "list", "values": ["yes","no"]} | {"kind": "decimal", "when": ">=", "value": "0", "message": ".."} | null"""
    v = rng.Validation
    spec = spec or {"kind": "any"}
    if set(spec) - {"kind", "values", "source", "when", "value", "value2", "message", "allow_empty"}:
        raise CalcError("bad_format", what=f"validation: {spec!r}")
    kind = spec.get("kind", "list")
    v.Type = uno.Enum("com.sun.star.sheet.ValidationType", _one_of(KINDS, "kind", kind))
    v.IgnoreBlankCells = bool(spec.get("allow_empty", True))
    first, second = (_operand(doc, spec.get(k, ""), kind if kind in ("date", "time") else "") for k in ("value", "value2"))
    if kind == "list":
        first = ";".join('"' + str(x).replace('"', '""') + '"' for x in spec.get("values", []))
    elif kind == "range":
        first = str(spec.get("source", ""))
    if any(reaches_outside("=" + f) for f in (first, second)):
        raise CalcError("external_formula")
    v.setOperator(uno.Enum("com.sun.star.sheet.ConditionOperator", _one_of(OPERATORS, "when", spec.get("when", "="))))
    v.setSourcePosition(rng.getCellByPosition(0, 0).CellAddress)
    v.setFormula1(first.removeprefix("="))
    v.setFormula2(second.removeprefix("="))
    v.ShowList = 1
    v.ShowErrorMessage = kind != "any"
    if spec.get("message"):
        v.ErrorMessage = str(spec["message"])
    rng.Validation = v


def _size(lines, name: str, v):
    if v == "auto":
        setattr(lines, f"Optimal{name}", True)
    else:
        setattr(lines, name, int(float(_is(name, v, (int, float))) * 100))       # millimetres


def apply(doc, a: Area, wanted: dict, border=None, conditional=None, validation=False, merge: bool | None = None,
          column_width=None, row_height=None, freeze: bool | None = None, shield=None, page_setup=None) -> dict:
    if column_width == "auto" and shield is not None and shield.touches(Area(a.sheet, a.c0, 0, a.c1, 1048575)):
        raise CalcError("privacy_width")         # the width would tell how long the hidden number is
    rng = get_range(doc, a)
    props = properties(doc, wanted)
    if freeze is not None and is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    for k, v in props:
        rng.setPropertyValue(k, v)
    if border is not None:
        _borders(rng, border)
    if conditional is not None:
        _conditions(doc, rng, conditional)
    if validation is not False:
        _validation(doc, rng, validation)
    if merge is not None:
        if merge and not rng.IsMerged and sum(1 for line in rng.getDataArray() for x in line if x != "") > 1:
            raise CalcError("merge_loses")
        rng.merge(merge)
    if column_width is not None:
        _size(rng.Columns, "Width", column_width)
    if row_height is not None:
        _size(rng.Rows, "Height", row_height)
    if freeze is not None:
        c = doc.CurrentController
        if c.ActiveSheet.RangeAddress.Sheet != a.sheet:
            raise CalcError("freeze_active")
        c.freezeAtPosition(a.c0, a.r0) if freeze else c.freezeAtPosition(0, 0)
    return page(doc, a, page_setup) if page_setup else {}
