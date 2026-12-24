"""Workbooks, addresses, the user's selection, and views that leave the user alone."""
from __future__ import annotations


import dataclasses
import io
import re
import zipfile
import urllib.parse

import uno
from com.sun.star.awt import Rectangle, WindowDescriptor

from .bridge import pv
from .ctx import block
from .errors import CalcError

MAX_ROW, MAX_COL = 1048575, 16383


# ---------------------------------------------------------------- workbooks

def open_docs(link) -> list:
    """Every workbook with a visible window. Hidden ones are our own (or another client's) helpers."""
    out, e = [], link.desktop.Components.createEnumeration()
    while e.hasMoreElements():
        d = e.nextElement()
        try:
            if (d.supportsService("com.sun.star.sheet.SpreadsheetDocument") and d.CurrentController
                    and d.CurrentController.Frame.ContainerWindow.isVisible()):
                out.append(d)
        except Exception:
            continue
    return out


def doc_name(doc) -> str:
    if doc.URL:
        return urllib.parse.unquote(doc.URL.rsplit("/", 1)[-1])
    return doc.Title


def doc_path(doc) -> str | None:
    return uno.fileUrlToSystemPath(doc.URL) if doc.URL.startswith("file:") else None


def front(link, docs: list):
    """The workbook the user looked at last. LibreOffice remembers it while another program has the focus."""
    try:
        now = link.desktop.CurrentComponent.RuntimeUID
    except Exception:
        return None
    return next((d for d in docs if d.RuntimeUID == now), None)


def pick(link, workbook: str | None, reading: bool = False):
    """Without a name: the only open workbook; for reading also the one in front. Changes need the name
    when more are open, because the user may have switched windows since Claude looked."""
    docs = open_docs(link)
    if not docs:
        raise CalcError("no_workbook")
    if workbook:
        hits = [d for d in docs if workbook in (doc_name(d), doc_path(d), d.Title)]
        if not hits:
            hits = [d for d in docs if doc_name(d).lower().startswith(workbook.lower())]
        if len(hits) == 1:
            return hits[0]
    elif len(docs) == 1:
        return docs[0]
    elif reading and (d := front(link, docs)):
        return d
    raise CalcError("which_workbook", names=", ".join(doc_path(d) or doc_name(d) for d in docs))


# ---------------------------------------------------------------- addresses

@dataclasses.dataclass(frozen=True)
class Area:
    sheet: int
    c0: int
    r0: int
    c1: int
    r1: int

    @property
    def cols(self):
        return self.c1 - self.c0 + 1

    @property
    def rows(self):
        return self.r1 - self.r0 + 1

    @property
    def size(self):
        return self.cols * self.rows

    def cross(self, o: "Area") -> "Area | None":
        if self.sheet != o.sheet:
            return None
        a = Area(self.sheet, max(self.c0, o.c0), max(self.r0, o.r0), min(self.c1, o.c1), min(self.r1, o.r1))
        return a if a.c0 <= a.c1 and a.r0 <= a.r1 else None

    def has(self, c: int, r: int) -> bool:
        return self.c0 <= c <= self.c1 and self.r0 <= r <= self.r1


def col_name(c: int) -> str:
    s = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(name: str) -> int:
    n = 0
    for ch in name.upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


def quote_sheet(name: str) -> str:
    return name if re.fullmatch(r"[^\W\d]\w*", name) else "'" + name.replace("'", "''") + "'"


def cell_name(c: int, r: int) -> str:
    return f"{col_name(c)}{r + 1}"


def area_name(doc, a: Area) -> str:
    s = cell_name(a.c0, a.r0)
    if (a.c0, a.r0) != (a.c1, a.r1):
        s += ":" + cell_name(a.c1, a.r1)
    return f"{quote_sheet(doc.Sheets.getByIndex(a.sheet).Name)}!{s}"


_CELL = re.compile(r"\$?([A-Za-z]{1,3})\$?([0-9]{1,7})$")
_COLS = re.compile(r"\$?([A-Za-z]{1,3}):\$?([A-Za-z]{1,3})$")
_ROWS = re.compile(r"\$?([0-9]{1,7}):\$?([0-9]{1,7})$")


def from_range_address(ra) -> Area:
    return Area(ra.Sheet, ra.StartColumn, ra.StartRow, ra.EndColumn, ra.EndRow)


def get_range(doc, a: Area):
    return doc.Sheets.getByIndex(a.sheet).getCellRangeByPosition(a.c0, a.r0, a.c1, a.r1)


def used_area(doc, sheet: int) -> Area:
    cur = doc.Sheets.getByIndex(sheet).createCursor()
    cur.gotoEndOfUsedArea(False)
    ra = cur.RangeAddress
    return Area(sheet, 0, 0, ra.EndColumn, ra.EndRow)


def split_sheet(text: str) -> tuple[str | None, str]:
    """'My sheet'!A1, List1!A1 or List1.A1 -> (sheet, rest)."""
    text = text.strip()
    if text.startswith("$"):
        text = text[1:]
    if text.startswith("'"):
        m = re.match(r"'((?:[^']|'')*)'[!.](.*)$", text, re.S)
        if not m:
            raise CalcError("bad_address", address=text)
        return m[1].replace("''", "'"), m[2]
    for sep in ("!", "."):
        if sep in text:
            left, rest = text.rsplit(sep, 1)
            return left, rest
    return None, text


def sheet_index(doc, name: str) -> int:
    names = doc.Sheets.ElementNames
    if name in names:
        return names.index(name)
    low = [i for i, n in enumerate(names) if n.lower() == name.lower()]
    if len(low) == 1:
        return low[0]
    raise CalcError("no_sheet", name=name)


def _corner(text: str) -> tuple[int, int] | None:
    m = _CELL.match(text)
    if not m:
        return None
    c, r = col_index(m[1]), int(m[2]) - 1
    return (c, r) if c <= MAX_COL and 0 <= r <= MAX_ROW else None


def active_sheet(doc) -> int:
    return doc.CurrentController.ActiveSheet.RangeAddress.Sheet


def parse_plain(text: str, sheet: int) -> Area | None:
    if m := _COLS.match(text):
        a, b = sorted((col_index(m[1]), col_index(m[2])))
        return Area(sheet, a, 0, b, MAX_ROW) if b <= MAX_COL else None
    if m := _ROWS.match(text):
        a, b = sorted((int(m[1]) - 1, int(m[2]) - 1))
        return Area(sheet, 0, a, MAX_COL, b) if 0 <= a and b <= MAX_ROW else None
    ends = [_corner(p) for p in text.split(":")]
    if len(ends) > 2 or None in ends:
        return None
    (c0, r0), (c1, r1) = ends[0], ends[-1]
    return Area(sheet, min(c0, c1), min(r0, r1), max(c0, c1), max(r0, r1))


def _named(doc, name: str) -> Area | None:
    dbs = doc.DatabaseRanges
    if dbs.hasByName(name):
        return from_range_address(dbs.getByName(name).DataArea)
    scopes = [doc.NamedRanges] + [doc.Sheets.getByIndex(i).NamedRanges for i in range(doc.Sheets.Count)]
    for names in scopes:
        if names.hasByName(name):
            target = names.getByName(name).getReferredCells()
            if target is not None:
                return from_range_address(target.RangeAddress)
    return None


def headings(doc, area: Area, ok=None) -> list[str | None]:
    """Texts of the first row. ok(column, row) says which cells may be compared with at all."""
    row = get_range(doc, Area(area.sheet, area.c0, area.r0, area.c1, area.r0)).getDataArray()[0]
    return [str(v).strip() if ok is None or v == "" or ok(area.c0 + i, area.r0) else None for i, v in enumerate(row)]


def resolve(doc, text: str, ok) -> Area:
    """Address, table, named range, or Sheet[Heading] / Table[Heading] (the column below a heading).

    ok(sheet, column, row) limits which cells may serve as headings; None allows all. For anything that comes from Claude pass
    shield.may_be_heading, otherwise a hit or a miss would confirm a guess of a private value."""
    text = text.strip()
    if m := re.match(r"(.+)\[([^\[\]]+)\]$", text):
        owner, heading = m[1].strip(), m[2].strip()
        area = _named(doc, owner)
        if area is None:
            name = owner[1:-1].replace("''", "'") if owner.startswith("'") and owner.endswith("'") else owner
            area = used_area(doc, sheet_index(doc, name))
            fit = ok and (lambda c, r: ok(area.sheet, c, r))
            for r in range(min(area.r1, 19) + 1):       # heading row: first of the top 20 that has it
                line = Area(area.sheet, area.c0, r, area.c1, area.r1)
                if heading in headings(doc, line, fit):
                    area = Area(area.sheet, area.c0, r, area.c1, MAX_ROW)
                    break
        cols = [i for i, h in enumerate(headings(doc, area, ok and (lambda c, r: ok(area.sheet, c, r)))) if h == heading]
        if len(cols) != 1:
            raise CalcError("no_heading", heading=heading, owner=owner)
        c = area.c0 + cols[0]
        return Area(area.sheet, c, min(area.r0 + 1, area.r1), c, area.r1)
    sheet, rest = split_sheet(text)
    if sheet is not None and (rest == "" or rest == "*"):
        return used_area(doc, sheet_index(doc, sheet))
    if sheet is not None and sheet in doc.Sheets.ElementNames or sheet is not None and _corner(rest.split(":")[0]):
        a = parse_plain(rest, sheet_index(doc, sheet))
        if a:
            return a
    if sheet is None and (a := parse_plain(text, active_sheet(doc))):
        return a
    if a := _named(doc, text):
        return a
    if text.strip("'") in doc.Sheets.ElementNames:
        return used_area(doc, sheet_index(doc, text.strip("'")))
    raise CalcError("bad_address", address=text)


# ---------------------------------------------------------------- the user's view

def selection(doc) -> list[Area]:
    sel = doc.CurrentController.Selection
    try:
        if sel.supportsService("com.sun.star.sheet.SheetCellRanges"):
            return [from_range_address(a) for a in sel.RangeAddresses]
        return [from_range_address(sel.RangeAddress)]
    except Exception:
        return []            # a chart or a picture is selected


def is_editing(doc) -> bool:
    """True while the user has a cell open for typing.

    With an open cell the view offers a transferable of the text being typed, which lacks the
    spreadsheet flavour. It is the only probe found that has no side effect (LibreOffice 26.8).
    """
    if sum(a.size for a in selection(doc)) > 100000:
        return False         # copying a huge selection would be slow; typing starts in one cell
    try:
        x = doc.CurrentController.getTransferable()
        return x is not None and not any("embed-source-xml" in f.MimeType for f in x.getTransferDataFlavors())
    except Exception:
        return False


def edited_cell(doc) -> Area | None:
    if not is_editing(doc):
        return None
    sel = selection(doc)
    return sel[0] if sel else None


@block
def keep_view(doc):
    """Put the user's sheet, selection and scroll position back if the block moved them."""
    c = doc.CurrentController
    sheet, sel, col, row = c.ActiveSheet, c.Selection, c.FirstVisibleColumn, c.FirstVisibleRow
    was = selection(doc)
    try:
        yield
    finally:
        try:
            if c.ActiveSheet.RangeAddress.Sheet != sheet.RangeAddress.Sheet:
                c.setActiveSheet(sheet)
            if was and selection(doc) != was:
                c.select(sel)
            if (c.FirstVisibleColumn, c.FirstVisibleRow) != (col, row):
                c.setFirstVisibleColumn(col)
                c.setFirstVisibleRow(row)
        except Exception:
            pass             # e.g. the sheet itself went away


@block
def quiet_view(link, doc):
    """A second, invisible view of the same open workbook, for pasting.

    Unlike the usual recipe it never calls attachFrame: on LibreOffice 26.8 that takes the
    keyboard from the user's window. Selecting here still ends an open cell edit, so callers
    must check is_editing() first.
    """
    frame = link.create("com.sun.star.frame.Frame")
    wd = WindowDescriptor()
    wd.Type = uno.Enum("com.sun.star.awt.WindowClass", "TOP")
    wd.WindowServiceName, wd.Bounds = "window", Rectangle(0, 0, 800, 600)
    frame.initialize(link.create("com.sun.star.awt.Toolkit").createWindow(wd))
    frame.setCreator(link.desktop)
    link.desktop.Frames.append(frame)
    try:
        view = doc.createDefaultViewController(frame)
        view.attachModel(doc)
        doc.connectController(view)
        frame.setComponent(view.ComponentWindow, view)
        yield view
    finally:
        frame.close(True)


def load(link, url: str, *args):
    """Open a document. In the office's main thread, like closing and storing: all of them repaint windows."""
    return link.main(lambda: link.desktop.loadComponentFromURL(url, "_blank", 0, tuple(args)))


@block
def scratch_doc(link):
    d = load(link, "private:factory/scalc", pv("Hidden", True))
    try:
        yield d
    finally:
        link.main(lambda: d.close(True))


def dump(link, doc, flt: str = "calc8", extra: tuple = ()) -> bytes:
    """The workbook as file bytes, in memory. Does not touch its name, state or an open cell."""
    out = link.create("com.sun.star.io.SequenceOutputStream")
    link.main(lambda: doc.storeToURL("private:stream", (pv("FilterName", flt), pv("OutputStream", out), *extra)))
    try:
        out.closeOutput()
    except Exception:
        pass                 # some filters close it themselves
    return out.getWrittenBytes().value


def _unlocked(ods: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(ods)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.infolist():
            data = old.read(item)
            if item.filename == "content.xml":
                data = re.sub(rb'(<table:table\b[^>]*?)\stable:protected="true"', rb"\1", data)
            new.writestr(item, data)
    return out.getvalue()


@block
def private_copy(link, doc=None, data: bytes | None = None, unlock: bool = False):
    """A hidden in-memory copy (macros and link updates off). Nothing is written to disk.
    unlock: sheets protected with a password can be changed in the copy."""
    raw = data if data is not None else dump(link, doc)
    if unlock:
        raw = _unlocked(raw)
    stream = link.create("com.sun.star.io.SequenceInputStream", uno.ByteSequence(raw))
    copy = load(link, "private:stream", pv("InputStream", stream), pv("FilterName", "calc8"), pv("Hidden", True),
                pv("MacroExecutionMode", 0), pv("UpdateDocMode", 0), pv("ReadOnly", False))
    if copy is None:
        raise CalcError("copy_failed")
    try:
        yield copy
    finally:
        link.main(lambda: copy.close(True))
