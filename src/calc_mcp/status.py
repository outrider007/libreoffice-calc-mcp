from __future__ import annotations

from . import cells, config, i18n, privacy
from .errors import CalcError
from .history import journal, track
from .sheets import (active_sheet, area_name, doc_name, doc_path, from_range_address, front, is_editing, open_docs, selection,
                     used_area)


def workbook(doc, shield, detail: bool) -> dict:
    out = {"name": doc_name(doc), "path": doc_path(doc), "unsaved_changes": doc.isModified()}
    names = doc.Sheets.ElementNames
    out["sheets"] = []
    private = 0
    for i, name in enumerate(names):
        if i in shield.sheets_hidden:
            private += 1
            continue
        s = {"name": name, "used": area_name(doc, used_area(doc, i)).rsplit("!", 1)[1]}
        if i == active_sheet(doc):
            s["active"] = True
        if not doc.Sheets.getByIndex(i).IsVisible:
            s["hidden_sheet"] = True
        out["sheets"].append(s)
    if private:
        out["private_sheets"] = private
    if shield.active:
        out["privacy"] = i18n.t("privacy_on")
        if w := shield.warnings():
            out["privacy_warnings"] = w
    if detail:
        dbs = doc.DatabaseRanges
        if dbs.Count:
            out["tables"] = {n: area_name(doc, from_range_address(dbs.getByName(n).DataArea)) 
                             for n in dbs.ElementNames if dbs.getByName(n).DataArea.Sheet not in shield.sheets_hidden}
        if doc.NamedRanges.Count:
            named = {n: doc.NamedRanges.getByName(n) for n in doc.NamedRanges.ElementNames[:100]}
            # a named expression can hold a number, e.g. the account size
            out["named_ranges"] = {n: x.Content if x.getReferredCells() or not shield.active else cells.HIDDEN
                                   for n, x in named.items()
                                   if not (y := x.getReferredCells()) or y.RangeAddress.Sheet not in shield.sheets_hidden}
    out[cells.LINE_KEY] = cells.selection_line(doc, selection(doc), shield)
    if is_editing(doc):
        out["user_is_typing_in"] = area_name(doc, selection(doc)[0])
    return out


def status(link) -> dict:
    docs = open_docs(link)
    first = front(link, docs)
    docs.sort(key=lambda d: d is not first)
    out = {"workbooks": []}
    for d in docs:
        try:
            out["workbooks"].append(workbook(d, privacy.shield_for(d, link), len(docs) <= 3))
        except CalcError as e:
            out["workbooks"].append({"name": doc_name(d), "path": doc_path(d), "error": str(e)})
        if len(docs) > 1 and d is first:
            out["workbooks"][-1]["in_front"] = True
    out["settings_file"] = str(config.path()) + ("" if config.path().exists() else " (-)")
    size = track.disk_size() / 1e6
    out["history_mb"] = round(size, 1)
    try:
        limit = config.load().history_limit_mb
    except CalcError:
        limit = 0
    if limit and size > limit:
        out["history_warning"] = i18n.t("history_big", size=round(size), path=str(journal.root()))
    if not docs:
        out["note"] = i18n.t("no_workbook")
    return out
