"""Things on a sheet that are not cells: charts, pivot tables, pictures, notes, shapes, form controls."""
from __future__ import annotations

import logging
import re

import uno
from com.sun.star.awt import Point, Rectangle, Size

from . import places
from .bridge import pv
from .ctx import block
from .errors import CalcError
from .format import colour
from .i18n import t
from .privacy import Shield
from .sheets import (Area, area_name, cell_name, doc_path, from_range_address, get_range, headings, is_editing, quiet_view, quote_sheet, resolve,
                     scratch_doc, used_area)

CHARTS = {"column": "BarDiagram", "bar": "BarDiagram", "line": "LineDiagram", "area": "AreaDiagram", "pie": "PieDiagram",
          "donut": "DonutDiagram", "scatter": "XYDiagram", "net": "NetDiagram", "stock": "StockDiagram", "bubble": "BubbleDiagram"}
LEGEND = {"none": None, "right": "RIGHT", "left": "LEFT", "top": "TOP", "bottom": "BOTTOM"}
FUNCTIONS = {"sum": "SUM", "count": "COUNT", "average": "AVERAGE", "max": "MAX", "min": "MIN", "product": "PRODUCT",
             "count_numbers": "COUNTNUMS", "stdev": "STDEV", "var": "VAR", "median": "MEDIAN"}
SHAPES = {"text": "TextShape", "rectangle": "RectangleShape", "ellipse": "EllipseShape", "line": "LineShape"}
CONTROLS = {"checkbox": "CheckBox", "listbox": "ListBox", "spin": "SpinButton"}
PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff"}
LINKED = PICTURES | {".pdf", ".ods", ".xlsx", ".csv", ".odt", ".docx", ".txt", ".md", ".mp4", ".webm"}      # nothing that runs
log = logging.getLogger("calc_mcp")
OPTIONS = {
    "chart": {"type", "range", "at", "width", "height", "title", "subtitle", "x_title", "y_title", "legend", "stacked", "headings",
              "labels", "data_labels", "colors", "lines_and_points"},
    "pivot": {"range", "at", "rows", "columns", "data", "filters", "refresh", "totals"},
    "image": {"path", "at", "width", "height", "link", "alt", "preview", "popup"},
    "note": {"at", "text", "visible"},
    "shape": {"type", "at", "width", "height", "text", "color", "line_color"},
    "control": {"type", "at", "width", "height", "text", "cell", "source", "min", "max"},
}


def _choice(table, name, value):
    if value not in table:
        raise CalcError("bad_choice", name=name, choices=", ".join(table))
    return table[value]


def _spot(doc, where, shield) -> tuple[Area, Point]:
    if not where:
        raise CalcError("missing", name="at")
    a = resolve(doc, where, shield.may_be_heading)
    p = get_range(doc, a).getCellByPosition(0, 0).Position
    return a, Point(p.X, p.Y)


def _mm(o: dict, name: str, default: float) -> int:
    v = o.get(name, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 1 <= v <= 2000:
        raise CalcError("bad_format", what=f"{name}: {v!r} (mm)")
    return int(v * 100)


def _free_name(taken, base: str) -> str:
    i = 1
    while f"{base} {i}" in taken:
        i += 1
    return f"{base} {i}"


# ---------------------------------------------------------------- finding

def _shapes(doc, sheet: int):
    page = doc.Sheets.getByIndex(sheet).DrawPage
    for i in range(page.Count):
        yield page.getByIndex(i)


def _kind(shape) -> str | None:
    kind = shape.ShapeType
    if kind.endswith("GraphicObjectShape"):
        return "image"
    if kind.endswith("ControlShape"):
        return "control"
    if kind.endswith(("OLE2Shape", "CaptionShape")):
        return None                      # charts have their own list; captions belong to notes, also to deleted ones
    return "shape"


def _anchor(doc, shape) -> str | None:
    try:
        a = shape.Anchor.CellAddress
        return cell_name(a.Column, a.Row)
    except Exception:
        return None


def listing(doc, shield: Shield) -> dict:
    out: dict[str, list] = {}
    for i, name in enumerate(doc.Sheets.ElementNames):
        if i in shield.sheets_hidden:
            continue
        sheet, add = doc.Sheets.getByIndex(i), lambda kind, **d: out.setdefault(kind, []).append({k: v for k, v in d.items() if v})
        for n in sheet.Charts.ElementNames:
            c = sheet.Charts.getByName(n)
            add("charts", name=n, sheet=name, ranges=[area_name(doc, from_range_address(r)) for r in c.Ranges],
                title=c.EmbeddedObject.Title.String if c.EmbeddedObject.HasMainTitle and not shield.active else None)
        for n in sheet.DataPilotTables.ElementNames:
            p = sheet.DataPilotTables.getByName(n)
            add("pivots", name=n, output=area_name(doc, from_range_address(p.OutputRange)),
                source=area_name(doc, from_range_address(p.SourceRange)))
        for s in _shapes(doc, i):
            if (kind := _kind(s)) and not (_anchor(doc, s) and shield.is_protected(i, s.Anchor.CellAddress.Column, s.Anchor.CellAddress.Row)):
                add(kind + "s", name=s.Name, sheet=name, at=_anchor(doc, s), type=s.ShapeType.rsplit(".", 1)[-1] if kind != "image" else None,
                    text=s.String[:100] if kind == "shape" and hasattr(s, "String") and not shield.active else None)
        n = sheet.Annotations.Count
        if n:
            out.setdefault("notes", []).append({"sheet": name, "count": n})
    return out


def _find(doc, kind: str, name: str, shield):
    """(sheet index, object)"""
    names = []
    for i in range(doc.Sheets.Count):
        if i in shield.sheets_hidden:
            continue
        sheet = doc.Sheets.getByIndex(i)
        if kind in ("chart", "pivot"):
            box = sheet.Charts if kind == "chart" else sheet.DataPilotTables
            if box.hasByName(name):
                return i, box.getByName(name)
            names += box.ElementNames
        else:
            for s in _shapes(doc, i):
                if _kind(s) == kind:
                    if s.Name == name:
                        return i, s
                    names.append(s.Name)
    raise CalcError("no_table", name=name, names=", ".join(names))


def _cell_at(sheet, x: int, y: int) -> tuple[int, int]:
    def last(n, start):                       # the last column or row that begins before the point
        lo, hi = 0, n - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if start(mid) < 0 else (lo, mid - 1)
        return lo
    return (last(sheet.Columns.Count, lambda c: sheet.getCellByPosition(c, 0).Position.X - x),
            last(sheet.Rows.Count, lambda r: sheet.getCellByPosition(0, r).Position.Y - y))


def _covers(doc, i: int, shape) -> Area:
    sheet, p, z = doc.Sheets.getByIndex(i), shape.Position, shape.Size
    return Area(i, *_cell_at(sheet, p.X + 1, p.Y + 1), *_cell_at(sheet, p.X + z.Width, p.Y + z.Height))


def reach(doc, sheet: int) -> tuple[int, int]:
    """The last column and row that a chart, picture or shape of the sheet covers; -1 without any."""
    areas = [_covers(doc, sheet, s) for s in _shapes(doc, sheet) if not s.ShapeType.endswith("CaptionShape")]
    return max((a.c1 for a in areas), default=-1), max((a.r1 for a in areas), default=-1)


def chart_area(doc, name: str) -> Area | None:
    """The cells under a chart."""
    for i in range(doc.Sheets.Count):
        for s in _ole(doc, i, name) if doc.Sheets.getByIndex(i).Charts.hasByName(name) else ():
            return _covers(doc, i, s)
    return None


# ---------------------------------------------------------------- charts

def _sources(doc, text: str, shield) -> list[Area]:
    """One or more ranges: "A1:A13;F1:F13". Whole columns are cut to the used part."""
    out = []
    for part in re.findall(r"(?:'(?:[^']|'')*'|[^;'])+", text):
        a = resolve(doc, part.strip() if "!" in part or not out else
                    f"{quote_sheet(doc.Sheets.getByIndex(out[0].sheet).Name)}!{part.strip()}", shield.may_be_heading)
        u = used_area(doc, a.sheet)
        out.append(Area(a.sheet, a.c0, a.r0, max(a.c0, min(a.c1, u.c1)), max(a.r0, min(a.r1, u.r1))))
    return out


def _chart(doc, o: dict, name: str, shield, old=None) -> dict:
    if old is None:
        if not o.get("range"):
            raise CalcError("missing", name="range")
        sources = _sources(doc, o["range"], shield)
        source = max(sources, key=lambda a: a.c1)
        at, p = _spot(doc, o.get("at") or f"{quote_sheet(doc.Sheets.getByIndex(source.sheet).Name)}!{cell_name(source.c1 + 2, source.r0)}", shield)
        charts = doc.Sheets.getByIndex(at.sheet).Charts
        name = name or _free_name([n for i in range(doc.Sheets.Count) for n in doc.Sheets.getByIndex(i).Charts.ElementNames], t("obj_chart"))
        if charts.hasByName(name):
            raise CalcError("name_taken", name=name)
        charts.addNewByName(name, Rectangle(p.X, p.Y, _mm(o, "width", 140), _mm(o, "height", 80)),
                            tuple(get_range(doc, a).RangeAddress for a in sources), o.get("headings", True), o.get("labels", True))
        sheet, table = at.sheet, charts.getByName(name)
    else:
        sheet, table = old
        name = table.Name
        if o.get("range"):
            table.Ranges = tuple(get_range(doc, a).RangeAddress for a in _sources(doc, o["range"], shield))
    chart = table.EmbeddedObject
    if old is None or "type" in o:
        kind = o.get("type", "column")
        chart.setDiagram(chart.createInstance("com.sun.star.chart." + _choice(CHARTS, "type", kind)))
        if kind in ("column", "bar"):
            chart.Diagram.Vertical = kind == "bar"
    d = chart.Diagram
    if old is None:                       # this way of making charts still has the look of the nineties
        for obj, prop in ((getattr(d, "Wall", None), "FillStyle"), (chart.Legend, "FillStyle"), (chart.Legend, "LineStyle")):
            try:
                setattr(obj, prop, uno.Enum("com.sun.star.drawing." + prop, "NONE"))
            except Exception:
                pass                      # a pie has no wall
        try:                              # names of the columns below the chart, not across negative values
            d.XAxis.LabelPosition = uno.Enum("com.sun.star.chart.ChartAxisLabelPosition", "OUTSIDE_START")
        except Exception:
            pass
    if "stacked" in o:
        mode = _choice({"none": 0, "stacked": 1, "percent": 2}, "stacked", o["stacked"])
        d.Stacked, d.Percent = mode == 1, mode == 2
    if "lines_and_points" in o:
        d.SymbolType = 1 if o["lines_and_points"] else -3
    for key, flag, obj in (("title", "HasMainTitle", "Title"), ("subtitle", "HasSubTitle", "SubTitle")):
        if key in o:
            setattr(chart, flag, bool(o[key]))
            if o[key]:
                getattr(chart, obj).String = str(o[key])
    for key, flag, obj in (("x_title", "HasXAxisTitle", "XAxisTitle"), ("y_title", "HasYAxisTitle", "YAxisTitle")):
        if key in o:
            setattr(d, flag, bool(o[key]))
            if o[key]:
                getattr(d, obj).String = str(o[key])
    if "legend" in o:
        side = _choice(LEGEND, "legend", o["legend"])
        chart.HasLegend = side is not None
        if side:
            chart.Legend.Alignment = uno.Enum("com.sun.star.chart.ChartLegendPosition", side)
    if "data_labels" in o:
        d.DataCaption = {"none": 0, "value": 1, "percent": 2, "text": 4}.get(o["data_labels"], 1 if o["data_labels"] else 0)
    if o.get("colors"):
        kind = chart.FirstDiagram.CoordinateSystems[0].ChartTypes[0]
        series, wanted = kind.DataSeries, [colour(c) for c in o["colors"]]
        if d.DiagramType.endswith(("PieDiagram", "DonutDiagram")):       # here the colours belong to the slices
            for one in series:
                for i, c in enumerate(wanted):
                    one.getDataPointByIndex(i).Color = c
        else:
            for one, c in zip(series, wanted):
                one.Color = c
    if old is not None and any(k in o for k in ("at", "width", "height")):
        for s in _ole(doc, sheet, name):
            _place(doc, s, o, shield)
    return {"chart": name, "ranges": [area_name(doc, from_range_address(r)) for r in table.Ranges]}


def _ole(doc, sheet: int, name: str):
    return [s for s in _shapes(doc, sheet) if s.ShapeType.endswith("OLE2Shape") and s.PersistName == name]


def _place(doc, shape, o: dict, shield):
    if o.get("at"):
        shape.Position = _spot(doc, o["at"], shield)[1]
    if "width" in o or "height" in o:
        shape.Size = Size(_mm(o, "width", shape.Size.Width / 100), _mm(o, "height", shape.Size.Height / 100))


# ---------------------------------------------------------------- pivot tables

def _pivot(doc, o: dict, name: str, shield, old=None) -> dict:
    if old is not None:
        i, table = old
        if o.get("refresh") or not o:
            table.refresh()
            return {"pivot": table.Name, "output": area_name(doc, from_range_address(table.OutputRange))}
        if missing := [k for k in ("rows", "data") if k not in o]:
            raise CalcError("missing", name=", ".join(missing))
        out = from_range_address(table.OutputRange)
        o = {"range": area_name(doc, from_range_address(table.SourceRange)), "at": area_name(doc, Area(i, out.c0, out.r0, out.c0, out.r0)), **o}
        name = table.Name
        doc.Sheets.getByIndex(i).DataPilotTables.removeByName(name)
    if not o.get("range"):
        raise CalcError("missing", name="range")
    if not o.get("data"):
        raise CalcError("missing", name="data")
    source = resolve(doc, o["range"], shield.may_be_heading)
    u = used_area(doc, source.sheet)
    source = Area(source.sheet, source.c0, source.r0, max(source.c0, min(source.c1, u.c1)), max(source.r0, min(source.r1, u.r1)))
    if shield.touches(source):
        raise CalcError("privacy_object")
    heads = headings(doc, source, shield.may_compare(source.sheet))
    if o.get("at"):
        at = resolve(doc, o["at"], shield.may_be_heading)
        u = used_area(doc, at.sheet)
        if at.c0 <= u.c1 and at.r0 <= u.r1 and \
                get_range(doc, Area(at.sheet, at.c0, at.r0, u.c1, u.r1)).queryContentCells(1 | 2 | 4 | 16).Count:
            raise CalcError("pivot_room", where=area_name(doc, Area(at.sheet, at.c0, at.r0, at.c0, at.r0)))
    else:
        title = _free_name(doc.Sheets.ElementNames, "Pivot")
        doc.Sheets.insertNewByName(title, source.sheet + 1)
        at = Area(source.sheet + 1, 0, 0, 0, 0)
    tables = doc.Sheets.getByIndex(at.sheet).DataPilotTables
    name = name or _free_name([n for i in range(doc.Sheets.Count) for n in doc.Sheets.getByIndex(i).DataPilotTables.ElementNames], "Pivot")
    if tables.hasByName(name):
        raise CalcError("name_taken", name=name)
    desc = tables.createDataPilotDescriptor()
    desc.setSourceRange(get_range(doc, source).RangeAddress)
    if "totals" in o:
        desc.ColumnGrand = desc.RowGrand = bool(o["totals"])
    desc.ShowFilterButton = False
    fields = desc.DataPilotFields

    def use(field, where):
        if field not in heads:
            raise CalcError("no_heading", heading=field, owner=area_name(doc, source))
        f = fields.getByName(field)
        f.Orientation = uno.Enum("com.sun.star.sheet.DataPilotFieldOrientation", where)
        return f
    for key, where in (("rows", "ROW"), ("columns", "COLUMN"), ("filters", "PAGE")):
        for field in o.get(key) or []:
            use(field, where)
    for item in o["data"]:
        item = {"field": item} if isinstance(item, str) else item
        f = use(item.get("field"), "DATA")
        f.Function = uno.Enum("com.sun.star.sheet.GeneralFunction", _choice(FUNCTIONS, "function", item.get("function", "sum")))
    tables.insertNewByName(name, get_range(doc, at).getCellByPosition(0, 0).CellAddress, desc)
    out = from_range_address(tables.getByName(name).OutputRange)
    return {"pivot": name, "output": area_name(doc, out), "area": out}


# ---------------------------------------------------------------- pictures, shapes, controls, notes

def _link(value: str) -> str:
    """Web and mail links, or a file. It is not read here, it opens only when the user clicks."""
    if re.match(r"(https?://|mailto:|#)", value, re.I):
        return value
    return places.find(value, LINKED).as_uri()


@block
def _unrecorded(doc):
    """Finishing touches on something just inserted: Ctrl+Z takes the whole thing away, and recording each
    of them crashed LibreOffice when undone."""
    doc.UndoManager.lock()
    try:
        yield
    finally:
        doc.UndoManager.unlock()


def _insert(link, doc, a: Area, make):
    """Put a shape on the sheet as one step that Ctrl+Z knows. LibreOffice records nothing when a shape is added
    directly, so it is made in a scratch workbook and pasted through an invisible view."""
    if is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    sheet = doc.Sheets.getByIndex(a.sheet)
    with scratch_doc(link) as tmp:
        shape = make(tmp)
        tmp.CurrentController.select(shape)
        clip = tmp.CurrentController.getTransferable()
        n = sheet.DrawPage.Count
        with quiet_view(link, doc) as view:
            view.setActiveSheet(sheet)
            view.select(sheet.getCellByPosition(a.c0, a.r0))
            view.insertTransferable(clip)
    if sheet.DrawPage.Count != n + 1:
        raise CalcError("copy_failed")
    shape = sheet.DrawPage.getByIndex(n)
    with _unrecorded(doc):
        shape.Position = sheet.getCellByPosition(a.c0, a.r0).Position
        shape.Anchor = sheet.getCellByPosition(a.c0, a.r0)
    return shape


def _smaller(link, provider, graphic, limit: int):
    px = graphic.SizePixel
    k = limit / max(px.Width, px.Height, 1)
    if k >= 1:
        return graphic
    stream = link.create("com.sun.star.io.TempFile")
    provider.storeGraphic(graphic, (pv("OutputStream", stream), pv("MimeType", "image/png"), pv("FilterData", uno.Any(
        "[]com.sun.star.beans.PropertyValue", (pv("PixelWidth", int(px.Width * k)), pv("PixelHeight", int(px.Height * k)))))))
    stream.seek(0)
    return provider.queryGraphic((pv("InputStream", stream),))


def _popup(doc, a: Area, graphic, width: int, ratio: float, text: str):
    """The large picture as the background of a cell note: Calc shows it while the mouse is over the cell,
    also when a picture lies on it. The office sizes that window by the text in it, so the width is made of margins,
    and the text (it adds an author and a date) is as good as invisible."""
    cell = get_range(doc, a).getCellByPosition(0, 0)
    doc.Sheets.getByIndex(a.sheet).Annotations.insertNew(cell.CellAddress, text)
    with _unrecorded(doc):
        for _ in range(3):
            _paint(cell, graphic, width, int(width * ratio))
            size = cell.Annotation.AnnotationShape.Size
            if abs(size.Width - width) < 50 and abs(size.Height - int(width * ratio)) < 50:
                return
            log.warning("popup: size %s x %s, trying again", size.Width, size.Height)      # seen once, never reproduced
        raise CalcError("copy_failed")


def _paint(cell, graphic, width: int, height: int):
    cell.Annotation.IsVisible = True
    s = cell.Annotation.AnnotationShape
    s.FillStyle = uno.Enum("com.sun.star.drawing.FillStyle", "BITMAP")
    s.FillBitmap = graphic
    s.FillBitmapMode = uno.Enum("com.sun.star.drawing.BitmapMode", "STRETCH")
    s.CharHeight, s.CharTransparence, s.Shadow, s.FillTransparence = 1.0, 100, False, 0
    s.TextAutoGrowWidth = s.TextAutoGrowHeight = False
    s.TextLeftDistance = s.TextRightDistance = max(0, width - 900) // 2
    s.TextMinimumFrameHeight = height
    s.setSize(Size(width, height))
    cell.Annotation.IsVisible = False


def _popup_note(doc, shape):
    """Index of the note that belongs to a picture with a popup, or None."""
    p = shape.Anchor.CellAddress if _anchor(doc, shape) else None
    notes = doc.Sheets.getByIndex(p.Sheet).Annotations if p else None
    for i in range(notes.Count if notes else 0):
        n = notes.getByIndex(i)
        if (n.Position.Column, n.Position.Row) == (p.Column, p.Row) and n.AnnotationShape.FillStyle.value == "BITMAP":
            return notes, i
    return None


def _describe(shape, o: dict):
    if "link" in o:
        shape.Hyperlink = _link(o["link"]) if o["link"] else ""
    if "alt" in o:
        shape.Description = str(o["alt"])


def _image(link, doc, o: dict, name: str, shield, old=None, granted=None) -> dict:
    if old is None:
        if not o.get("path"):
            raise CalcError("missing", name="path")
        a, _ = _spot(doc, o.get("at"), shield)
        if o.get("popup"):
            if shield.is_protected(a.sheet, a.c0, a.r0):
                raise CalcError("privacy_no_write", where=area_name(doc, a))
            if get_range(doc, a).getCellByPosition(0, 0).Annotation.String:
                raise CalcError("popup_note", where=area_name(doc, a))
    elif "popup" in o or ("at" in o and _popup_note(doc, old[1])):
        raise CalcError("popup_change")
    else:
        shape = old[1]
    if o.get("path"):
        path = places.allowed(o["path"], PICTURES, granted)
        if not path.is_file():
            raise CalcError("no_file", path=str(path))
        provider = link.create("com.sun.star.graphic.GraphicProvider")
        graphic = provider.queryGraphic((pv("URL", path.as_uri()),))
        if graphic is None:
            raise CalcError("no_file", path=str(path))
        px, full = graphic.SizePixel, graphic
        if o.get("popup") or o.get("preview") or "link" in o:             # keep the workbook small
            graphic = _smaller(link, provider, full, 400 if o.get("popup") else 1000)
        ratio = px.Height / px.Width if px.Width else 1
    if old is None:
        name = name or _free_name([s.Name for s in _shapes(doc, a.sheet)], t("obj_image"))
        if o.get("popup") and not {"width", "height"} & set(o):              # as large as the cell allows
            box = get_range(doc, a).Size
            o = {**o, "width": max(1, min(box.Width, box.Height / ratio) / 100 - 0.5)}
        w = _mm(o, "width", o["height"] / ratio if o.get("height") else 60)
        size = Size(w, _mm(o, "height", w * ratio / 100))

        def make(tmp):
            x = tmp.createInstance("com.sun.star.drawing.GraphicObjectShape")
            x.Size = size
            tmp.Sheets.getByIndex(0).DrawPage.add(x)
            x.Graphic, x.Name = graphic, name
            return x
        shape = _insert(link, doc, a, make)
        with _unrecorded(doc):
            shape.ResizeWithCell = bool(o.get("popup"))
            _describe(shape, o)
        if o.get("popup"):
            wide = _mm({"popup": 180 if o["popup"] is True else o["popup"]}, "popup", 180)
            _popup(doc, a, _smaller(link, provider, full, 1600), wide, ratio, str(o.get("alt") or path.name)[:40])
    else:
        if o.get("path"):
            shape.Graphic = graphic
        if ("width" in o) != ("height" in o):            # one side given: keep the picture's own proportions
            px = shape.Graphic.SizePixel
            if not (px.Width and px.Height):
                px = shape.Size
            o = {**o, **({"height": o["width"] * px.Height / px.Width} if "width" in o else {"width": o["height"] * px.Width / px.Height})}
        _place(doc, shape, o, shield)
        _describe(shape, o)
    out = {"image": shape.Name, "at": _anchor(doc, shape)}
    if o.get("popup") and (saved := doc_path(doc)) and not saved.lower().endswith((".ods", ".ots")):
        out["warning"] = t("popup_format")
    return out


def _dress(shape, o: dict):
    if "text" in o:
        shape.String = str(o["text"])
    for key, style, prop in (("color", "FillStyle", "FillColor"), ("line_color", "LineStyle", "LineColor")):
        if key in o:
            c = colour(o[key])
            setattr(shape, style, uno.Enum("com.sun.star.drawing." + style, "NONE" if c < 0 else "SOLID"))
            if c >= 0:
                setattr(shape, prop, c)


def _shape(link, doc, o: dict, name: str, shield, old=None) -> dict:
    if old is None:
        kind = o.get("type", "text")
        service = _choice(SHAPES, "type", kind)
        a, _ = _spot(doc, o.get("at"), shield)
        name = name or _free_name([s.Name for s in _shapes(doc, a.sheet)], t("obj_shape"))

        def make(tmp):
            x = tmp.createInstance("com.sun.star.drawing." + service)
            x.Size = Size(_mm(o, "width", 50), _mm(o, "height", 15) if kind != "line" else int(float(o.get("height", 0)) * 100))
            tmp.Sheets.getByIndex(0).DrawPage.add(x)
            x.Name = name
            _dress(x, o)
            return x
        shape = _insert(link, doc, a, make)
    else:
        shape = old[1]
        _place(doc, shape, o, shield)
        _dress(shape, o)
    return {"shape": shape.Name, "at": _anchor(doc, shape)}


def _bind(doc, model, o: dict, shield):
    if "text" in o:
        model.Label = str(o["text"])
    if "min" in o:
        model.SpinValueMin = int(o["min"])
    if "max" in o:
        model.SpinValueMax = int(o["max"])
    if o.get("cell"):
        c = resolve(doc, o["cell"], shield.may_be_heading)
        address = get_range(doc, c).getCellByPosition(0, 0).CellAddress
        model.setValueBinding(doc.createInstanceWithArguments("com.sun.star.table.CellValueBinding", (_named("BoundCell", address),)))
    if o.get("source"):
        r = get_range(doc, resolve(doc, o["source"], shield.may_be_heading)).RangeAddress
        model.Dropdown = True
        model.setListEntrySource(doc.createInstanceWithArguments("com.sun.star.table.CellRangeListSource", (_named("CellRange", r),)))


def _control(link, doc, o: dict, name: str, shield, old=None) -> dict:
    """A check box, a list or a spin button tied to a cell."""
    for key in ("cell", "source"):
        if o.get(key) and shield.touches(resolve(doc, o[key], shield.may_be_heading)):
            raise CalcError("privacy_object")
    if old is None:
        kind = _choice(CONTROLS, "type", o.get("type", "checkbox"))
        a, _ = _spot(doc, o.get("at"), shield)
        name = name or _free_name([s.Name for s in _shapes(doc, a.sheet)], t("obj_control"))

        def make(tmp):
            x = tmp.createInstance("com.sun.star.drawing.ControlShape")
            x.Control = tmp.createInstance("com.sun.star.form.component." + kind)
            x.Size = Size(_mm(o, "width", 40), _mm(o, "height", 6))
            tmp.Sheets.getByIndex(0).DrawPage.add(x)
            x.Name = x.Control.Name = name
            return x
        shape = _insert(link, doc, a, make)
        with _unrecorded(doc):
            _bind(doc, shape.Control, o, shield)
    else:
        shape = old[1]
        _place(doc, shape, o, shield)
        _bind(doc, shape.Control, o, shield)
    return {"control": shape.Name, "at": _anchor(doc, shape)}


def _named(name, value):
    from com.sun.star.beans import NamedValue
    n = NamedValue()
    n.Name, n.Value = name, value
    return n


def _note(doc, o: dict, shield, delete: bool = False) -> dict:
    a, _ = _spot(doc, o.get("at"), shield)
    if shield.is_protected(a.sheet, a.c0, a.r0):
        raise CalcError("privacy_no_write", where=area_name(doc, Area(a.sheet, a.c0, a.r0, a.c0, a.r0)))
    notes = doc.Sheets.getByIndex(a.sheet).Annotations
    before = None
    for i in range(notes.Count):
        p = notes.getByIndex(i).Position
        if (p.Column, p.Row) == (a.c0, a.r0):
            before = notes.getByIndex(i).String
            if delete or "text" in o:
                notes.removeByIndex(i)
            break
    where = area_name(doc, Area(a.sheet, a.c0, a.r0, a.c0, a.r0))
    if delete:
        if before is None:
            raise CalcError("no_note", where=where)
        return {"changed": where, "deleted_note": before}
    cell = get_range(doc, a).getCellByPosition(0, 0)
    if o.get("text"):
        notes.insertNew(cell.CellAddress, str(o["text"]))
    if "visible" in o:
        cell.Annotation.IsVisible = bool(o["visible"])
    return {"changed": where, **({"before": before} if before else {})}


# ---------------------------------------------------------------- one entry

def run(link, doc, shield, action: str, kind: str, name: str, o: dict, granted=None) -> dict:
    """Runs inside undo_step in the office's main thread. `granted`: a picture the user has just agreed to."""
    if kind not in OPTIONS:
        raise CalcError("bad_choice", name="kind", choices=", ".join(OPTIONS))
    if extra := set(o) - OPTIONS[kind]:
        raise CalcError("bad_options", names=", ".join(sorted(extra)), choices=", ".join(sorted(OPTIONS[kind])))
    if kind == "note":
        return _note(doc, o, shield, action == "delete")
    if action != "create" and not name:
        raise CalcError("missing", name="name")
    old = _find(doc, kind, name, shield) if action != "create" else None
    if action == "delete":
        i, x = old
        if kind == "chart":
            for s in _ole(doc, i, name):                 # removing the shape can be undone
                doc.Sheets.getByIndex(i).DrawPage.remove(s)
            if doc.Sheets.getByIndex(i).Charts.hasByName(name):
                doc.Sheets.getByIndex(i).Charts.removeByName(name)
        elif kind == "pivot":
            doc.Sheets.getByIndex(i).DataPilotTables.removeByName(name)
        else:
            if kind == "image" and (found := _popup_note(doc, x)):
                found[0].removeByIndex(found[1])
            doc.Sheets.getByIndex(i).DrawPage.remove(x)
        return {"deleted": name}
    if kind == "chart":
        return _chart(doc, o, name, shield, old)
    if kind == "pivot":
        return _pivot(doc, o, name, shield, old)
    if kind == "image":
        return _image(link, doc, o, name, shield, old, granted)
    return _shape(link, doc, o, name, shield, old) if kind == "shape" else _control(link, doc, o, name, shield, old)
