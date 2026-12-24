"""Listing the history and restoring from it."""
from __future__ import annotations

import datetime
import re

from .. import cells as cellmod
from ..errors import CalcError
from ..privacy import Shield
from ..sheets import (Area, area_name, cell_name, parse_plain, private_copy, sheet_index)
from . import track, versions
from .journal import Journal


def _expand(entry: dict) -> dict[str, dict[str, list]]:
    """Any entry as {sheet: {cell: [before, after]}}."""
    if "cells" in entry:
        return entry["cells"]
    if "before" not in entry:
        return {}
    corner = parse_plain(entry["at"], 0)
    after = entry.get("after")
    block = {}
    for r, line in enumerate(entry["before"]):
        for c, v in enumerate(line):
            w = after[r][c] if after else None
            if after is None or v != w:
                block[cell_name(corner.c0 + c, corner.r0 + r)] = [v, w]
    return {entry["sheet"]: block}


def changes(ident: str):
    """Every change, oldest first: Claude's intent and result joined into one."""
    for name, until in reversed(track.family(ident)):
        open_ones: dict[str, dict] = {}
        for e in Journal(name).entries():
            if until and e.get("time", "") >= until:
                break
            if e.get("damaged"):
                continue
            if e.get("phase") == "intent":
                open_ones[e["id"]] = e
            elif e.get("phase") == "done" and e.get("of") in open_ones:
                first = open_ones.pop(e["of"])
                yield {**first, **{k: v for k, v in e.items() if k in ("after", "private_after", "cells", "private", "count")},
                       "version_after": e.get("version"), "history": name}
            elif e.get("phase") == "failed":
                open_ones.pop(e.get("of"), None)
            elif "phase" not in e:
                yield {**e, "history": name}
        for e in open_ones.values():
            yield {**e, "unfinished": True, "history": name}


def _content(v):
    return v["f"] if isinstance(v, dict) else None if v == "" else cellmod._tidy(v)


def _visible(doc, shield, entry, sheet: str, cell: str) -> bool:
    """Old contents are shown only when they were not private then, are not now, and the rules are the same."""
    if not shield.active:
        return True
    if entry.get("rules") != track.rules_mark(shield) or sheet not in doc.Sheets.ElementNames:
        return False
    if cell in entry.get("private", {}).get(sheet, ()) or cell in entry.get("private_before", ()) or \
            cell in entry.get("private_after", ()):
        return False
    return not shield.touches(parse_plain(cell, doc.Sheets.ElementNames.index(sheet)))


def _sheet_label(doc, shield, name: str) -> str:
    if shield.active and (name not in doc.Sheets.ElementNames or doc.Sheets.ElementNames.index(name) in shield.sheets_hidden):
        return cellmod.HIDDEN
    return name


def listing(doc, j: Journal, shield, area: Area | None, author: str | None, since: str | None, entry_id: str | None,
            limit: int) -> dict:
    sheet = doc.Sheets.getByIndex(area.sheet).Name if area else None
    out, more = [], False
    for e in reversed(list(changes(j.ident))):
        if (author and e["author"] != author) or (since and e["time"] < since) or (entry_id and e["id"] != entry_id):
            continue
        cells = _expand(e)
        if area:
            if sheet not in cells:
                continue
            hit = {k: v for k, v in cells[sheet].items() if (p := parse_plain(k, area.sheet)) and area.has(p.c0, p.r0)}
            if not hit:
                continue
            cells = {sheet: hit}
        if len(out) >= limit:
            more = True
            break
        line = {"id": e["id"], "time": e["time"][:19].replace("T", " "), "author": e["author"], "what": e.get("label") or e["tool"]}
        if e.get("answer") and e.get("where") and _sheet_label(doc, shield, e["sheet"]) == e["sheet"]:
            line["where"] = e["where"]
        for k in ("client", "undone", "unfinished", "answer"):
            if e.get(k):
                line[k] = e[k]
        for k in ("sheets_gone", "sheets_new"):
            if e.get(k):
                line[k] = [_sheet_label(doc, shield, n) for n in e[k]]
        if v := e.get("version"):
            line["version_before" if e["author"] == "claude" else "version"] = v
        if e.get("version_after"):
            line["version_after"] = e["version_after"]
        if e.get("count", 0) > track.MAX_CELLS:
            line["cells_changed"] = e["count"]
        room, shown = 2000 if entry_id else 12, {}
        total = sum(len(b) for b in cells.values())
        for name, block in cells.items():
            for cell, (v, w) in block.items():
                if room <= 0:
                    break
                room -= 1
                ok = _visible(doc, shield, e, name, cell)
                if name in doc.Sheets.ElementNames:
                    where = area_name(doc, parse_plain(cell, doc.Sheets.ElementNames.index(name)))
                else:
                    where = f"{name}!{cell}"
                if shield.active and _sheet_label(doc, shield, name) != name:
                    where = cellmod.HIDDEN
                shown[where] = [_content(v), _content(w)] if ok else [cellmod.HIDDEN, cellmod.HIDDEN]
        if shown:
            line["cells_before_after"] = shown
            if total > len(shown):
                line["cells_total"] = total
        if entry_id and e.get("params") and not shield.active:
            line["params"] = e["params"]
        out.append(line)
    result = {"changes": out}
    if more:
        result["more"] = True
    if damaged := j.verify():
        result["warning"] = f"history altered outside LibreOffice Calc MCP at: {', '.join(damaged[:20])}"
    return result


def find_version(j: Journal, wanted: str) -> tuple[Journal, str]:
    """A version by its name or a part of it, or the last one stored before a time (YYYY-MM-DD HH:MM)."""
    family = [Journal(i) for i, _ in track.family(j.ident)]
    if m := re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)(?:[ T](\d\d):(\d\d)(?::(\d\d))?)?", wanted):
        try:
            limit = datetime.datetime(*(int(x or d) for x, d in zip(m.groups(), (0, 0, 0, 23, 59, 59))), 999999).astimezone()
        except ValueError:
            raise CalcError("no_version", name=wanted) from None
        # The same contents are stored once, under the time they first appeared, so the names alone are not enough:
        # the journal says when the workbook held them again.
        for h, (_, until) in zip(family, track.family(j.ident)):
            end = min(limit, datetime.datetime.fromisoformat(until)) if until else limit
            stored = set(versions.names(h))
            times = [(datetime.datetime.strptime(n[:15], "%Y%m%d-%H%M%S").astimezone(), n) for n in stored]
            times += [(datetime.datetime.fromisoformat(e["time"]), e["version"]) for e in h.entries()
                      if e.get("version") in stored and "time" in e]
            if hits := [(when, i, n) for i, (when, n) in enumerate(times) if when <= end]:
                return h, max(hits)[2]
    else:
        for h in family:
            if hits := [n for n in versions.names(h) if wanted in n]:
                return h, hits[-1]
    raise CalcError("no_version", name=wanted)


def from_version(link, h: Journal, name: str, doc, area: Area, shield):
    """Contents of the same area in a stored version, and which of its cells were private there."""
    sheet = doc.Sheets.getByIndex(area.sheet).Name
    with private_copy(link, data=versions.load(h, name)) as copy:
        i = sheet_index(copy, sheet)
        old = Area(i, area.c0, area.r0, area.c1, area.r1)
        rows = track.contents(copy, old)
        if not shield.active:
            return rows, lambda r, c: False
        then = Shield(copy, shield.rules, shield.create)
        hits = {(r, c) for r in range(old.rows) for c in range(old.cols) if then.is_protected(i, old.c0 + c, old.r0 + r)} \
            if then.touches(old) else set()
        return rows, lambda r, c: (r, c) in hits


def from_entry(j: Journal, entry_id: str, doc, area: Area | None, shield):
    """The contents a change replaced: (where, rows). Cells the change did not touch stay as they are now."""
    e = next((e for e in changes(j.ident) if e["id"] == entry_id), None)
    if e is None or not (cells := _expand(e)):
        raise CalcError("no_change", id=entry_id)
    if area is None:
        if len(cells) != 1:
            raise CalcError("restore_which", sheets=", ".join(cells))
        sheet = sheet_index(doc, next(iter(cells)))
    else:
        sheet = area.sheet
    block = cells.get(doc.Sheets.getByIndex(sheet).Name, {})
    spots = {(p.c0, p.r0): v[0] for k, v in block.items() if (p := parse_plain(k, sheet)) and (area is None or area.has(p.c0, p.r0))}
    if not spots:
        raise CalcError("no_change", id=entry_id)
    cs, rs = [c for c, _ in spots], [r for _, r in spots]
    a = Area(sheet, min(cs), min(rs), max(cs), max(rs))
    rows = track.contents(doc, a)
    for (c, r), v in spots.items():
        rows[r - a.r0][c - a.c0] = v
    if not shield.active:
        return a, rows, lambda r, c: False
    name = doc.Sheets.getByIndex(sheet).Name
    marked = set(e.get("private", {}).get(name, ())) | set(e.get("private_before", ()))
    other_rules = e.get("rules") != track.rules_mark(shield)          # then nobody knows what was private
    return a, rows, lambda r, c: other_rules or cell_name(a.c0 + c, a.r0 + r) in marked


