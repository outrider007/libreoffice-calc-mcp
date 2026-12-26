"""Writing values and formulas as one undo step, without disturbing the user."""
from __future__ import annotations


import datetime as dt
import re

import uno
from com.sun.star.lang import Locale

from . import cells, formulas, privacy, system
from .bridge import interruptible, pv
from .ctx import block
from .errors import CalcError
from .history import track
from .i18n import t
from .sheets import Area, area_name, cell_name, edited_cell, get_range, is_editing, keep_view, quiet_view, scratch_doc

PREFIX = "Claude: "
MAX_OVERWRITE = 500
BULK_FROM = 800
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$")
_OUTSIDE = re.compile(r"\b(WEBSERVICE|DDE|RTD|SQL\.REQUEST|EXTERN\.\w+)\s*\(|'?[a-z][a-z0-9+.-]*://|'file:|\[[^\]]*\.\w{2,5}\]|'[^']*'#", re.I)
_NOT_LOOKS = {"AbsoluteName", "CellStyle", "ChartColumnAsLabel", "ChartRowAsLabel", "FormatID", "Position", "Size"}      # never "default"


def reaches_outside(formula: str) -> bool:
    """Formulas that fetch data from the web, other programs or other files."""
    without_text = re.sub(r'"(?:[^"]|"")*"', '""', formula)
    return bool(_OUTSIDE.search(without_text)) or formulas.outside(formula)


KEEP = object()          # put_back: leave this cell alone


@block
def undo_step(link, doc, label: str):
    u = doc.UndoManager
    link.step = None

    def enter():
        titles = u.getAllUndoActionTitles()
        u.enterUndoContext(PREFIX + label)
        return titles

    def leave():
        u.leaveUndoContext()                 # a step that changed nothing leaves no trace
        if u.getAllUndoActionTitles() != before:
            link.step = PREFIX + label
    before = link.main(enter)
    try:
        yield
    finally:
        link.main(leave)


@block
def _calm(doc):
    doc.lockControllers()
    try:
        yield
    finally:
        doc.unlockControllers()


def top_step(doc) -> str:
    return (doc.UndoManager.getAllUndoActionTitles() or ("",))[0]


def take_back(link, doc, label: str, area: Area | None = None, before: list | None = None) -> bool:
    """Undo our own step after a failure, if it left one: the step before may have the same name. When the user has done something since, their step stays
    and the old contents are written back over ours. Returns whether the step is gone."""
    if link.step != PREFIX + label:
        return False
    link.step = None

    def go():
        if top_step(doc) == PREFIX + label:
            with keep_view(doc):
                doc.UndoManager.undo()
            return True
        return False
    if link.main(go):
        return True
    if area is not None and any(x == PREFIX + label for x in doc.UndoManager.getAllUndoActionTitles()):
        with undo_step(link, doc, t("did_take_back", title=label)):
            put_back(link, doc, area, before)
        return True
    return False


def shape(data) -> list[list]:
    if not isinstance(data, list) or not data:
        raise CalcError("bad_values")
    if not isinstance(data[0], list):
        data = [data]
    if not all(isinstance(line, list) and line for line in data):
        raise CalcError("bad_values")
    for line in data:
        for v in line:
            if v is not None and not isinstance(v, (str, int, float)):
                raise CalcError("bad_values")
            if isinstance(v, (int, float)) and not abs(v) < 1.7e308:       # also nan
                raise CalcError("bad_values")
    width = max(len(line) for line in data)
    out = [line + [None] * (width - len(line)) for line in data]
    if not all(v is None or isinstance(v, (str, int, float, bool)) for line in out for v in line):
        raise CalcError("bad_values")
    return out


def target_area(at: Area, data: list[list]) -> Area:
    rows, cols = len(data), len(data[0])
    if at.size > 1 and (at.rows, at.cols) != (rows, cols):
        raise CalcError("shape", rows=rows, cols=cols, want_rows=at.rows, want_cols=at.cols)
    return Area(at.sheet, at.c0, at.r0, at.c0 + cols - 1, at.r0 + rows - 1)


def _format_key(doc, kind: str) -> int:
    f = doc.NumberFormats
    if kind == "bool":
        return f.getStandardFormat(1024, Locale())
    want = 6 if kind == "datetime" else 2            # NumberFormat.DATETIME / DATE
    return f.getStandardFormat(want, Locale())


def _put(doc, sheet, c: int, r: int, v, keys: dict):
    cell = sheet.getCellByPosition(c, r)
    if isinstance(v, bool):
        cell.Value = float(v)
        cell.NumberFormat = keys.setdefault("bool", _format_key(doc, "bool"))
    elif isinstance(v, (int, float)):
        cell.Value = float(v)
    elif v.startswith("=") and len(v) > 1:
        cell.Formula = v
    elif v == "":
        cell.String = ""
    elif v.startswith("'"):
        cell.String = v[1:]
    elif _DATE.match(v) or _DATETIME.match(v):
        try:
            d = dt.datetime.fromisoformat(v)
        except ValueError:
            cell.String = v
            return
        n = doc.NullDate
        cell.Value = (d - dt.datetime(n.Year, n.Month, n.Day)) / dt.timedelta(days=1)
        kind = "date" if _DATE.match(v) else "datetime"
        if not doc.NumberFormats.getByKey(cell.NumberFormat).Type & 2:      # keep the user's own date format
            cell.NumberFormat = keys.setdefault(kind, _format_key(doc, kind))
    else:
        cell.String = v


def _plain(v) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)) or (
        isinstance(v, str) and not v.startswith(("=", "'")) and not _DATE.match(v) and not _DATETIME.match(v))


def _clean(rng) -> bool:
    """Empty, and with nothing set on the cells: only there is bulk pasting safe. It replaces everything the cells
    have (font, wrapping, validation, conditional formatting...) and over contents it would ask."""
    if rng.queryContentCells(1 | 2 | 4 | 8 | 16).Count or rng.getUniqueCellFormatRanges().Count != 1 or rng.IsMerged \
            or rng.getCellByPosition(0, 0).CellStyle not in ("", "Default"):       # they all look the same, so one tells
        return False
    names = tuple(p.Name for p in rng.PropertySetInfo.Properties if p.Name not in _NOT_LOOKS)
    return all(s.value == "DEFAULT_VALUE" for s in rng.getPropertyStates(names))


def _paste(link, doc, a: Area, data) -> bool:
    with scratch_doc(link) as tmp:
        src = tmp.Sheets.getByIndex(0).getCellRangeByPosition(0, 0, a.cols - 1, a.rows - 1)
        src.setDataArray(tuple(tuple(float(v) if not isinstance(v, str) else v for v in line) for line in data))
        if is_editing(doc):      # select() in any workbook, even a hidden one, ends an open cell edit
            return False
        tmp.CurrentController.select(src)
        clip = tmp.CurrentController.getTransferable()
        with quiet_view(link, doc) as view:
            sheet = doc.Sheets.getByIndex(a.sheet)
            view.setActiveSheet(sheet)
            view.select(sheet.getCellByPosition(a.c0, a.r0))
            view.insertTransferable(clip)
    return True


def written(a: Area, data) -> list[Area]:
    """The parts of the area that really change: one strip per column, without the skipped cells at its ends."""
    out = []
    for c in range(a.cols):
        rows = [r for r in range(a.rows) if data[r][c] is not None]
        if rows:
            out.append(Area(a.sheet, a.c0 + c, a.r0 + rows[0], a.c0 + c, a.r0 + rows[-1]))
    return out


def settle(shield, shift=None):
    """The privacy filter after a change. Raises when the change made a rule point elsewhere; the caller
    then takes the change back."""
    new = shield.renew()
    if shield.active:
        new.check_settled(shield, shift)
    return new


def fill(link, doc, a: Area, data: list[list]) -> None:
    """Put data into the area. Must run inside undo_step."""
    sheet = doc.Sheets.getByIndex(a.sheet)
    if a.size >= BULK_FROM and all(_plain(v) for line in data for v in line) and _clean(get_range(doc, a)):
        if link.main(lambda: _paste(link, doc, a, data)):
            return
    todo = [(c, r, v) for r, line in enumerate(data) for c, v in enumerate(line) if v is not None]
    todo.sort(key=lambda x: isinstance(x[2], str) and x[2].startswith("="))      # formulas last
    keys: dict = {}
    _each(link, doc, todo, lambda x: _put(doc, sheet, a.c0 + x[0], a.r0 + x[1], x[2], keys))


def _each(link, doc, todo: list, put):
    """In one call to the main thread, about 1 ms for a cell. With pauses the typing would be more fluent, but a cell the
    user confirms in a pause would belong to our undo step and disappear with it. Keys typed meanwhile wait and are not lost."""
    def go():
        if len(todo) <= 100:
            for x in todo:
                put(x)
        else:
            with _calm(doc):
                for x in todo:
                    put(x)
    if todo:
        link.main(go)


def _rectangles(spots: set):
    """Cells of array formulas with the same text -> rectangles (c0, r0, c1, r1) that hold no other cell."""
    left = set(spots)
    while left:
        r0, c0 = min((r, c) for c, r in left)
        c1 = c0
        while (c1 + 1, r0) in left:
            c1 += 1
        r1 = r0
        while all((c, r1 + 1) in left for c in range(c0, c1 + 1)):
            r1 += 1
        left -= {(c, r) for c in range(c0, c1 + 1) for r in range(r0, r1 + 1)}
        yield c0, r0, c1, r1


def put_back(link, doc, a: Area, rows: list[list]) -> None:
    """Contents as recorded in the history (see track.contents). Must run inside undo_step."""
    sheet, arrays, todo = doc.Sheets.getByIndex(a.sheet), {}, []
    for r, line in enumerate(rows):
        for c, v in enumerate(line):
            if isinstance(v, dict) and v["f"].startswith("{="):
                arrays.setdefault(v["f"], []).append((c, r))
            elif v is not KEEP:
                todo.append((c, r, v))

    def put(x):
        c, r, v = x
        cell = sheet.getCellByPosition(a.c0 + c, a.r0 + r)
        if isinstance(v, dict):
            cell.Formula = v["f"]
        elif isinstance(v, (int, float)):
            cell.Value = float(v)
        else:
            cell.String = v or ""

    def put_arrays():
        for f, spots in arrays.items():
            for c0, r0, c1, r1 in _rectangles(set(spots)):
                sheet.getCellRangeByPosition(a.c0 + c0, a.r0 + r0, a.c0 + c1, a.r0 + r1).setArrayFormula(f[1:-1])

    def everything():
        _each(link, doc, todo, put)
        put_arrays()
    link.main(everything)


def filled_count(doc, a: Area) -> int:
    ranges = get_range(doc, a).queryContentCells(1 | 2 | 4 | 16).RangeAddresses
    return sum((x.EndColumn - x.StartColumn + 1) * (x.EndRow - x.StartRow + 1) for x in ranges)


def check(doc, a: Area, data, allow_external: bool, shield) -> None:
    """Before any formula from Claude gets into a cell."""
    if shield.active and any(isinstance(v, str) and v.startswith("=") and re.search(r"\bSTYLE\s*\(", v, re.I) for line in data for v in line):
        raise CalcError("privacy_style")         # the look of a cell would tell what its value may not
    if not allow_external and any(isinstance(v, str) and v.startswith("=") and reaches_outside(v)
                                  for line in data for v in line):
        raise CalcError("external_formula")
    for v in (v for line in data for v in line if isinstance(v, str) and v.startswith("=")):
        formulas.check_addresses(v, whole=system.WINDOWS)
    if any(privacy.private_file(f, doc) for line in data for v in line if isinstance(v, str) and v.startswith("=")
           for f in formulas.outside_files(v)):
        raise CalcError("external_private")
    open_cell = edited_cell(doc)
    if open_cell and a.cross(open_cell):
        raise CalcError("user_is_editing", cell=area_name(doc, open_cell))
    sheet = doc.Sheets.getByIndex(a.sheet)
    if sheet.isProtected():
        raise CalcError("sheet_protected", name=sheet.Name)


def mismatches(a: Area, data, after) -> list[str]:
    """Cells whose content is not what was written: usually the user typed there meanwhile."""
    bad = []
    for r, line in enumerate(data):
        for c, v in enumerate(line):
            if v is None:
                continue
            got = after[r][c]
            if isinstance(v, bool):
                ok = got.value in (int(v), "TRUE", "FALSE")
            elif isinstance(v, (int, float)):
                ok = isinstance(got.value, (int, float)) and abs(got.value - v) <= 1e-9 * max(1, abs(v)) or (
                    isinstance(got.value, str) and got.value[:4].isdigit())        # a number shown as a date
            elif v.startswith("=") and len(v) > 1:
                ok = got.formula is not None
            elif _DATE.match(v) or _DATETIME.match(v):
                ok = str(got.value).replace("T", " ")[:16] == v.replace("T", " ")[:16]
            else:
                ok = str(got.value) == v.removeprefix("'")
            if not ok:
                bad.append(cell_name(a.c0 + c, a.r0 + r))
    return bad


def same_content(rows, expected) -> bool:
    if len(rows) != len(expected) or any(len(a) != len(b) for a, b in zip(rows, expected)):
        return False
    for line, want in zip(rows, expected):
        for cell, w in zip(line, want):
            if isinstance(w, str) and w.startswith("="):
                if (cell.formula or "").replace(" ", "") != w.replace(" ", ""):
                    return False
            elif (None if cell.value == "" else cell.value) != (None if w == "" else w):
                return False
    return True


def write(link, doc, at: Area, values, shield, expected=None, label: str | None = None,
          allow_external: bool = False, allow_large: bool = False) -> dict:
    data = shape(values)
    a = target_area(at, data)
    check(doc, a, data, allow_external, shield)
    for part in written(a, data):
        shield.check_write(part)
    want = None if expected is None else shape(expected)

    def look() -> list:
        now = cells.look(doc, a, shield)
        if want is not None:
            if any(c.masked for line in now for c in line):
                raise CalcError("expected_masked")
            if not same_content(now, want):
                raise CalcError("changed_meanwhile", where=area_name(doc, a), now=str(cells.values(now))[:2000])
        return now
    before = look()
    full = filled_count(doc, a)
    if full > MAX_OVERWRITE and not allow_large:
        raise CalcError("too_much", count=full, limit=MAX_OVERWRITE)
    where = area_name(doc, a)
    title = (label or t("did_write", where=where))[:120]

    old = None
    outside = any(isinstance(v, str) and v.startswith("=") and reaches_outside(v) for line in data for v in line)

    def put():
        """In one go in the main thread: nothing the user does can come between the look, the check and the writing."""
        nonlocal before, old
        before, old = look(), track.contents(doc, a)
        with undo_step(link, doc, title):
            interruptible(lambda: fill(link, doc, a, data))

    def change():
        link.step = None
        links = set(doc.ExternalDocLinks.ElementNames)
        try:
            link.main(put)
            renewed = settle(shield)
            get_range(doc, a).getDataArray()                 # links to other files appear when a cell is calculated
            now = set(doc.ExternalDocLinks.ElementNames)
            if now - links and not allow_external:
                raise CalcError("external_formula")
            if (outside or now - links) and any(privacy.private_file(u, doc, u in links) for u in now):
                raise CalcError("external_private")
            return renewed
        except BaseException:
            take_back(link, doc, title, a, old)
            raise
    shield = track.perform(link, doc, shield, "calc_write", title, change, a, keep_version=allow_large)
    real = cells.raw(doc, a)
    after = shield.mask(a, real)
    out = {"changed": where}
    if a.size <= 400:
        out["before"], out["after"] = cells.values(before), cells.values(after)
        if f := cells.formulas(doc, a, after):
            out["formulas"] = f
    else:
        out["cells"], out["overwritten"] = a.size, full
        out["after_first_rows"] = cells.values(after[:5])
    if p := cells.problems(a, after):
        out["formula_errors"] = dict(list(p.items())[:50])
    if bad := [] if shield.touches(a) else mismatches(a, data, real):
        out["not_as_written"] = bad[:50]
        out["note"] = t("not_as_written")
    return out


def replace(link, doc, a: Area, pieces: dict, shield, label: str | None = None) -> dict:
    """Text in text cells only. Private cells are left out without saying whether they matched."""
    if any(not isinstance(k, str) or not k or not isinstance(v, str) for k, v in pieces.items()):
        raise CalcError("bad_values")
    rng, found = get_range(doc, a), {}
    rx = re.compile("|".join(re.escape(k) for k in sorted(pieces, key=len, reverse=True)))
    for x in rng.queryContentCells(cells.F_STRING).RangeAddresses:
        part = Area(a.sheet, x.StartColumn, x.StartRow, x.EndColumn, x.EndRow)
        for r, line in enumerate(get_range(doc, part).getDataArray(), part.r0):
            for c, v in enumerate(line, part.c0):
                if isinstance(v, str) and (new := rx.sub(lambda m: pieces[m[0]], v)) != v and not shield.is_protected(a.sheet, c, r):
                    found[r, c] = "'" + new if new else ""       # text stays text
    note = {"note": t("replace_private")} if shield.touches(a) else {}
    if not found:
        return {"replaced_cells": 0, **note}
    r0, r1 = min(r for r, _ in found), max(r for r, _ in found)
    c0, c1 = min(c for _, c in found), max(c for _, c in found)
    if len(found) > MAX_OVERWRITE or (r1 - r0 + 1) * (c1 - c0 + 1) > 500_000:
        raise CalcError("replace_large", count=len(found), limit=MAX_OVERWRITE)
    data = [[found.get((r, c)) for c in range(c0, c1 + 1)] for r in range(r0, r1 + 1)]
    result = write(link, doc, Area(a.sheet, c0, r0, c1, r1), data, shield, None, label or t("did_replace", where=area_name(doc, a)), allow_large=True)
    return {"replaced_cells": len(found), "changed": result["changed"], "cells": [cell_name(c, r) for r, c in list(found)[:100]], **note,
            **{k: result[k] for k in ("not_as_written",) if k in result}}


def restore(link, doc, a: Area, rows, shield, source: str, secret=lambda r, c: False):
    """Old contents back into their place. secret(row, column) tells which of them were private; those
    may return only to a place that is private too. Returns the renewed privacy filter."""
    check(doc, a, [[None]], True, shield)
    now = track.contents(doc, a)
    # an array formula goes back whole: a part of it would begin counting from another cell
    broken = {v["f"] for new, cur in zip(rows, now) for v, w in zip(new, cur) if isinstance(v, dict) and v["f"].startswith("{=") and v != w}
    rows = [[KEEP if v == w and not (isinstance(v, dict) and v["f"] in broken) else v for v, w in zip(new, cur)] for new, cur in zip(rows, now)]
    if shield.active:
        for r, line in enumerate(rows):
            for c, v in enumerate(line):
                if v is KEEP:
                    continue
                if secret(r, c) and not shield.is_direct(a.sheet, a.c0 + c, a.r0 + r):
                    raise CalcError("privacy_restore")
                shield.check_write(Area(a.sheet, a.c0 + c, a.r0 + r, a.c0 + c, a.r0 + r))
    title, old = t("did_restore", where=area_name(doc, a)), now

    def put():
        with undo_step(link, doc, title):
            interruptible(lambda: put_back(link, doc, a, rows))

    def change():
        link.step = None
        try:
            link.main(put)
            return settle(shield)
        except BaseException:
            take_back(link, doc, title, a, old)
            raise
    return track.perform(link, doc, shield, "calc_restore", title, change, a, {"from": source}, keep_version=True)


def undo(link, doc, shield, steps: int) -> dict:
    u, done = doc.UndoManager, []
    if is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    for _ in range(steps):
        titles = u.getAllUndoActionTitles()
        if not titles or not titles[0].startswith(PREFIX):
            if done:
                break
            raise CalcError("undo_user" if titles else "undo_nothing", title=titles[0] if titles else "")

        def change():
            def go():
                if top_step(doc) != titles[0]:          # the user was faster
                    raise CalcError("undo_user", title=top_step(doc))
                with keep_view(doc):
                    u.undo()
                try:
                    return settle(shield)
                except CalcError:
                    with keep_view(doc):
                        u.redo()
                    raise
            return link.main(go)
        shield = track.perform(link, doc, shield, "calc_undo", t("did_undo", title=titles[0]), change, versions_only=False)
        done.append(titles[0])
    return {"undone": done, "next": (u.getAllUndoActionTitles() or (None,))[0]}
