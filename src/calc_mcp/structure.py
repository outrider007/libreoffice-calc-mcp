"""Sheets, rows, columns, tables, names, sorting, filters, outline, copying."""
from __future__ import annotations

import uno
from com.sun.star.sheet import TableFilterField2
from com.sun.star.table import TableSortField

from . import read, write
from .bridge import pv
from .errors import CalcError
from .sheets import (MAX_ROW, Area, area_name, from_range_address, get_range, headings, is_editing, quote_sheet, resolve,
                     sheet_index)
from .write import MAX_OVERWRITE

MOVING = {"insert_rows", "delete_rows", "insert_columns", "delete_columns", "add_table_rows", "sort", "copy", "move", "clear"}
# after these the rules may point to other addresses, because the cells themselves moved
SHIFTING = {"insert_rows", "delete_rows", "insert_columns", "delete_columns", "add_table_rows"}
FILTERS = {"=": 2, "!=": 3, ">": 4, ">=": 5, "<": 6, "<=": 7, "empty": 0, "not empty": 1, "contains": 12, "not contains": 13,
           "begins": 14, "ends": 16}


def how_many(action: str, a: Area, args: dict) -> int:
    """Rows or columns to insert: as asked, otherwise as many as the range has."""
    return args.get("count") or (a.rows if action.endswith("rows") else a.cols)


def _need(args: dict, *names: str):
    for n in names:
        if args.get(n) in (None, "", []):
            raise CalcError("missing", name=n)
    return [args[n] for n in names]


def _new_sheet_name(doc, name: str) -> str:
    if doc.Sheets.hasByName(name):
        raise CalcError("name_taken", name=name)
    return name


def _guard_delete(doc, a: Area, allow_large: bool):
    n = write.filled_count(doc, read.clip(doc, a))
    if n > MAX_OVERWRITE and not allow_large:
        raise CalcError("too_much", count=n, limit=MAX_OVERWRITE)


def _table(doc, name: str):
    if not doc.DatabaseRanges.hasByName(name):
        raise CalcError("no_table", name=name, names=", ".join(doc.DatabaseRanges.ElementNames))
    return doc.DatabaseRanges.getByName(name)


def _column(doc, a: Area, key, shield) -> int:
    """A heading or a column letter -> position inside the area."""
    if isinstance(key, str):
        heads = headings(doc, a, shield.may_compare(a.sheet))
        if heads.count(key) == 1:
            return heads.index(key)
        try:
            c = resolve(doc, f"{quote_sheet(doc.Sheets.getByIndex(a.sheet).Name)}!{key}:{key}", shield.may_be_heading).c0
            if a.c0 <= c <= a.c1:
                return c - a.c0
        except CalcError:
            pass
    raise CalcError("no_heading", heading=key, owner=area_name(doc, a))


def _whole(action: str, a: Area) -> Area:
    return Area(a.sheet, 0, a.r0, 16383, a.r1) if action.endswith("rows") else Area(a.sheet, a.c0, 0, a.c1, 1048575)


def shift_of(doc, action: str, a: Area | None, args: dict):
    """Where cells go because of the action: a function area -> list of right places afterwards. None: nowhere."""
    if action not in SHIFTING:
        return None
    if action == "add_table_rows":
        t = from_range_address(_table(doc, args.get("name")).DataArea)
        n, last = len(write.shape(args.get("rows"))), t.r1 - (1 if _table(doc, args.get("name")).TotalsRow else 0)

        def grown(x: Area):
            right = [x]
            if x.sheet == t.sheet and t.c0 <= x.c0 and x.c1 <= t.c1:
                if x.r0 > last:
                    right.append(Area(x.sheet, x.c0, x.r0 + n, x.c1, x.r1 + n))
                elif x.r1 >= last:
                    right.append(Area(x.sheet, x.c0, x.r0, x.c1, x.r1 + n))
            return right
        return grown
    rows, count = action.endswith("rows"), how_many(action, a, args)
    at, end = (a.r0, a.r1) if rows else (a.c0, a.c1)
    top = 1048575 if rows else 16383

    def ends(lo: int, hi: int):
        if action.startswith("insert"):
            return (lo + count if lo >= at else lo), (min(top, hi + count) if hi >= at else hi)
        cut = end - at + 1
        lo2 = lo - cut if lo > end else min(lo, at)
        hi2 = hi - cut if hi > end else min(hi, at - 1)
        return lo2, (top if hi == top else hi2)

    def moved(x: Area):
        if x.sheet != a.sheet:
            return [x]
        if rows:
            r0, r1 = ends(x.r0, x.r1)
            return [Area(x.sheet, x.c0, r0, x.c1, r1)]
        c0, c1 = ends(x.c0, x.c1)
        return [Area(x.sheet, c0, x.r0, c1, x.r1)]
    return moved


def _check_privacy(doc, shield, action: str, a: Area | None, args: dict):
    if not shield.active:
        return
    if action == "add_table_rows":              # what is below the table moves down
        db = _table(doc, args.get("name"))
        t = from_range_address(db.DataArea)
        shield.check_move(t.sheet)
        shield.check_rows(Area(t.sheet, t.c0, t.r1 + (0 if db.TotalsRow else 1), t.c1, MAX_ROW))
    if a is None:
        return
    if action in SHIFTING or action in ("sort", "copy", "move"):
        shield.check_move(a.sheet)
    if action == "sort":
        b = read.clip(doc, a)
        shield.check_rows(Area(b.sheet, b.c0, min(b.r1, b.r0 + bool(args.get("has_header", True))), b.c1, b.r1))
    reach = _whole(action, a) if action in ("delete_rows", "delete_columns") else a
    if action in ("delete_rows", "delete_columns", "clear", "move") and any(reach.cross(f) for f in shield.fixed):
        raise CalcError("privacy_heading", where=area_name(doc, a))
    if action in ("copy", "move") and shield.touches(a):
        raise CalcError("privacy_no_move")
    if action == "clear":
        shield.check_write(a)
    if action in ("sort", "filter"):
        for key in args.get("by") or args.get("criteria") or []:
            name = key.get("column") if isinstance(key, dict) else key
            c = a.c0 + _column(doc, a, name, shield)
            first = a.r0 if action == "sort" and not args.get("has_header", True) else a.r0 + 1
            if shield.touches(Area(a.sheet, c, first, c, a.r1)):
                raise CalcError("privacy_no_key", column=name)


def add_table_rows(link, doc, shield, name: str, rows: list, allow_external: bool) -> Area:
    """New rows at the end of a table: it grows, formulas, formats and validation continue from the last row."""
    db = _table(doc, name)
    a = from_range_address(db.DataArea)
    data = write.shape(rows)
    if len(data[0]) > a.cols:
        raise CalcError("shape", rows=len(data), cols=len(data[0]), want_rows=len(data), want_cols=a.cols)
    totals = 1 if db.TotalsRow else 0
    last = a.r1 - totals
    if last <= a.r0:
        raise CalcError("table_empty", name=name)
    sheet = doc.Sheets.getByIndex(a.sheet)
    new = Area(a.sheet, a.c0, last + 1, a.c1, last + len(data))
    write.check(doc, new, data, allow_external, shield)
    for part in write.written(Area(a.sheet, a.c0, last + 1, a.c0 + len(data[0]) - 1, new.r1), data):
        shield.check_write(part)
    below = get_range(doc, new)
    if totals or below.queryContentCells(1 | 2 | 4 | 8 | 16).Count:
        sheet.insertCells(below.RangeAddress, uno.Enum("com.sun.star.sheet.CellInsertMode", "DOWN"))
    pattern = get_range(doc, Area(a.sheet, a.c0, last, a.c1, last))
    for r in range(new.r0, new.r1 + 1):
        sheet.copyRange(sheet.getCellByPosition(a.c0, r).CellAddress, pattern.RangeAddress)
    get_range(doc, new).clearContents(1 | 2 | 4 | 8)               # keep only formulas and looks
    grown = db.DataArea
    grown.EndRow = max(a.r1, new.r1 + totals)
    if (now := from_range_address(db.DataArea)).r1 != grown.EndRow:
        grown.StartRow = now.r0
        db.DataArea = grown
    write.fill(link, doc, Area(a.sheet, a.c0, new.r0, a.c0 + len(data[0]) - 1, new.r1), data)
    return new


def run(link, doc, shield, action: str, a: Area | None, args: dict, allow_large: bool = False) -> dict:
    """Runs inside undo_step. Returns what to report."""
    if action in MOVING and is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    if a is not None and doc.Sheets.getByIndex(a.sheet).isProtected():
        raise CalcError("sheet_protected", name=doc.Sheets.getByIndex(a.sheet).Name)
    _check_privacy(doc, shield, action, a, args)
    sheets, sheet = doc.Sheets, doc.Sheets.getByIndex(a.sheet) if a else None
    name, new_name = args.get("name"), args.get("new_name")

    if action in ("insert_rows", "insert_columns"):
        lines, at = (sheet.Rows, a.r0) if action == "insert_rows" else (sheet.Columns, a.c0)
        n = how_many(action, a, args)
        lines.insertByIndex(at, n)
        return {"changed": f"{quote_sheet(sheet.Name)}: {n} × {action}, {area_name(doc, a)}"}
    if action in ("delete_rows", "delete_columns"):
        whole = _whole(action, a)
        _guard_delete(doc, whole, allow_large)
        where = area_name(doc, a)
        sheet.Rows.removeByIndex(a.r0, a.rows) if action == "delete_rows" else sheet.Columns.removeByIndex(a.c0, a.cols)
        return {"changed": where, "deleted": a.rows if action == "delete_rows" else a.cols}
    if action == "clear":
        _guard_delete(doc, a, allow_large)
        get_range(doc, a).clearContents(1 | 2 | 4 | 16)
        return {"changed": area_name(doc, a)}

    if action == "add_sheet":
        _need(args, "new_name")
        sheets.insertNewByName(_new_sheet_name(doc, new_name), sheets.Count if args.get("position") is None else args["position"])
        return {"changed": new_name}
    if action in ("rename_sheet", "copy_sheet", "move_sheet", "hide_sheet", "show_sheet"):
        _need(args, "name")
        i = sheet_index(doc, name)
        target = sheets.getByIndex(i)
        if action == "rename_sheet":
            _need(args, "new_name")
            target.Name = _new_sheet_name(doc, new_name)
            return {"changed": new_name, "was": name}
        if action == "copy_sheet":
            _need(args, "new_name")
            if shield.active and shield.touches(Area(i, 0, 0, 16383, 1048575)):
                raise CalcError("privacy_no_move")
            sheets.copyByName(target.Name, _new_sheet_name(doc, new_name), sheets.Count if args.get("position") is None else args["position"])
            return {"changed": new_name}
        if action == "move_sheet":
            sheets.moveByName(target.Name, args.get("position") or 0)
        else:
            if action == "hide_sheet" and sum(sheets.getByIndex(k).IsVisible for k in range(sheets.Count)) == 1:
                raise CalcError("last_sheet")
            target.IsVisible = action == "show_sheet"
        return {"changed": target.Name}

    if action == "create_table":
        _need(args, "name")
        if a is None:
            raise CalcError("missing", name="range")
        if doc.DatabaseRanges.hasByName(name) or doc.NamedRanges.hasByName(name):
            raise CalcError("name_taken", name=name)
        doc.DatabaseRanges.addNewByName(name, get_range(doc, a).RangeAddress)
        db = doc.DatabaseRanges.getByName(name)
        db.ContainsHeader = True
        db.AutoFilter = bool(args.get("autofilter", True))
        return {"changed": area_name(doc, a), "table": name}
    if action == "add_table_rows":
        _need(args, "name", "rows")
        new = add_table_rows(link, doc, shield, name, args["rows"], bool(args.get("allow_external")))
        return {"changed": area_name(doc, new), "table_now": area_name(doc, from_range_address(_table(doc, name).DataArea)), "area": new}
    if action == "name_range":
        _need(args, "name")
        if doc.DatabaseRanges.hasByName(name) or doc.NamedRanges.hasByName(name):
            raise CalcError("name_taken", name=name)
        rng = get_range(doc, a)
        doc.NamedRanges.addNewByName(name, rng.AbsoluteName, rng.getCellByPosition(0, 0).CellAddress, 0)
        return {"changed": f"{name} = {area_name(doc, a)}"}
    if action == "remove_name":
        _need(args, "name")
        for names in (doc.NamedRanges, doc.DatabaseRanges):
            if names.hasByName(name):
                names.removeByName(name)
                return {"changed": name}
        raise CalcError("no_table", name=name, names=", ".join(doc.NamedRanges.ElementNames + doc.DatabaseRanges.ElementNames))

    if a is None:
        raise CalcError("missing", name="range")
    a = read.clip(doc, a)
    rng = get_range(doc, a)
    if action == "sort":
        fields = []
        for key in _need(args, "by")[0]:
            key = {"column": key} if isinstance(key, str) else key
            f = TableSortField()
            f.Field, f.IsAscending = _column(doc, a, key.get("column"), shield), not key.get("descending", False)
            fields.append(f)
        rng.sort((pv("SortFields", uno.Any("[]com.sun.star.table.TableSortField", tuple(fields))),
                  pv("ContainsHeader", args.get("has_header", True)), pv("IsSortColumns", False)))
        return {"changed": area_name(doc, a)}
    if action in ("filter", "clear_filter"):
        d = rng.createFilterDescriptor(True)
        d.ContainsHeader = True
        fields = []
        for key in (args.get("criteria") or []) if action == "filter" else []:
            f = TableFilterField2()
            f.Field = _column(doc, a, key.get("column"), shield)
            f.Operator = write_choice("when", key.get("when", "="))
            f.IsNumeric = isinstance(key.get("value"), (int, float))
            if f.IsNumeric:
                f.NumericValue = float(key["value"])
            else:
                f.StringValue = str(key.get("value", ""))
            fields.append(f)
        d.setFilterFields2(tuple(fields))
        rng.filter(d)
        return {"changed": area_name(doc, a)}
    if action in ("group", "ungroup"):
        way = uno.Enum("com.sun.star.table.TableOrientation", "COLUMNS" if args.get("columns") else "ROWS")
        sheet.group(rng.RangeAddress, way) if action == "group" else sheet.ungroup(rng.RangeAddress, way)
        return {"changed": area_name(doc, a)}
    if action in ("copy", "move"):
        to = resolve(doc, _need(args, "to")[0], shield.may_be_heading)
        target = Area(to.sheet, to.c0, to.r0, to.c0 + a.cols - 1, to.r0 + a.rows - 1)
        shield.check_move(target.sheet)
        shield.check_write(target)
        _guard_delete(doc, target, allow_large)
        cell = get_range(doc, target).getCellByPosition(0, 0).CellAddress
        (sheet.copyRange if action == "copy" else sheet.moveRange)(cell, rng.RangeAddress)
        return {"changed": area_name(doc, target), "area": target}
    raise CalcError("bad_choice", name="action", choices=action)


def write_choice(name: str, value):
    if value not in FILTERS:
        raise CalcError("bad_choice", name=name, choices=", ".join(FILTERS))
    return FILTERS[value]
