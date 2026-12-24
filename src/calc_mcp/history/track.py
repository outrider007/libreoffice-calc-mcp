"""Links an open workbook with its history and finds what changed.

The last known contents of every tracked workbook are kept in <data>/state (outside the history,
because they are overwritten). Whoever holds the write lock compares them with the workbook, so
it does not matter which Claude process does it, and nothing is recorded twice. The same
comparison finds changes made while no server was running.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import pathlib
import time
import zlib

from .. import config, lock, privacy
from ..bridge import pipe_file
from ..errors import CalcError
from ..i18n import t

from ..sheets import (Area, area_name, cell_name, doc_name, doc_path, get_range, is_editing, open_docs, parse_plain,
                      used_area)
from . import journal, versions
from .journal import Journal

log = logging.getLogger("calc_mcp")
MAX_CELLS = 5000             # a bigger change is kept as whole versions, not cell by cell
client = os.environ.get("CALC_MCP_CLIENT", "")
_session: set[str] = set()          # histories this process has already written to
_signature: dict[str, tuple] = {}
_full: dict[str, float] = {}        # when to compare even though nothing seems to have changed
_rest: dict[str, float] = {}        # big workbooks are read less often


# ---------------------------------------------------------------- identity

def _key(link, doc) -> str:
    """The same open document, for as long as it stays open."""
    pipe = os.stat(pipe_file(link.pipe))
    return f"{pipe.st_ino}-{pipe.st_mtime_ns}-{doc.RuntimeUID}"


def lookup(link, doc) -> Journal | None:
    """The history of this workbook, if there is one. Follows a workbook that got a new name."""
    key, path = _key(link, doc), doc_path(doc)
    entries = journal.index_entries()
    by_key = next((e for e in reversed(entries) if e.get("key") == key), None)
    if by_key:
        old = by_key.get("path")
        if path == old or path is None:
            return Journal(by_key["ident"])
        if old is None:                    # an unnamed workbook was saved for the first time
            journal.add_to_index(ident=by_key["ident"], key=key, path=path, name=doc_name(doc))
            return Journal(by_key["ident"])
        ident = journal.new_ident(doc_name(doc))       # Save as: a branch with its own future
        journal.add_to_index(ident=ident, key=key, path=path, name=doc_name(doc), parent=by_key["ident"])
        if state := _load_state(by_key["ident"]):
            _save_state(ident, state["cells"], state["marks"])
        return Journal(ident)
    if path:
        by_path = next((e for e in reversed(entries) if e.get("path") == path), None)
        if by_path:
            journal.add_to_index(ident=by_path["ident"], key=key, path=path, name=doc_name(doc))
            return Journal(by_path["ident"])
    return None


def start(link, doc) -> Journal:
    j = lookup(link, doc)
    if j is None:
        ident = journal.new_ident(doc_name(doc))
        journal.add_to_index(ident=ident, key=_key(link, doc), path=doc_path(doc), name=doc_name(doc))
        j = Journal(ident)
    return j


def branch(link, doc, copy) -> None:
    """A copy of the workbook opened by us: it has the same past, and every name the original has had."""
    j = lookup(link, doc)
    journal.add_to_index(ident=journal.new_ident(doc_name(doc)), key=_key(link, copy), path=None, name=doc_name(copy), parent=j.ident)


def family(ident: str) -> list[tuple[str, str | None]]:
    """This history and the ones it branched from: [(id, only entries before this time)]"""
    entries, out, until = journal.index_entries(), [], None
    while ident and ident not in [i for i, _ in out]:
        out.append((ident, until))
        link = next((e for e in entries if e.get("ident") == ident and e.get("parent")), None)
        ident, until = (link["parent"], link["time"]) if link else (None, None)
    return out


def names_of(link, doc) -> list[str]:
    """Every name and path this workbook has had. Privacy rules hold for all of them."""
    j = lookup(link, doc)            # an unreadable history raises: better no reading than a forgotten rule
    if j is None:
        return []
    idents = {i for i, _ in family(j.ident)}
    return [x for e in journal.index_entries() if e.get("ident") in idents for x in (e.get("name"), e.get("path")) if x]


# ---------------------------------------------------------------- contents

def contents(doc, a: Area) -> list[list]:
    """What was typed into the cells: numbers and texts as they are, formulas as {"f": "=..."}."""
    rng = get_range(doc, a)
    out = []
    for values, forms in zip(rng.getDataArray(), rng.getFormulaArray()):
        # a text that merely looks like a formula comes back the same from both
        out.append([{"f": f} if f.startswith(("=", "{=")) and v != f else v for v, f in zip(values, forms)])
    return out


def _state(doc) -> dict:
    out = {}
    for i, name in enumerate(doc.Sheets.ElementNames):
        used, rows = used_area(doc, i), []
        step = max(1, 100_000 // used.cols)          # short reads, so that typing never waits long
        for r in range(0, used.r1 + 1, step):
            rows += contents(doc, Area(i, 0, r, used.c1, min(used.r1, r + step - 1)))
        out[name] = rows
    return out


def _state_file(ident: str) -> pathlib.Path:
    return config.data_dir() / "state" / f"{ident}.z"


def _load_state(ident: str) -> dict | None:
    """{"cells": {sheet: rows}, "marks": what was private then}"""
    try:
        state = json.loads(zlib.decompress(_state_file(ident).read_bytes()))
        return state if "cells" in state and "marks" in state else None
    except (OSError, ValueError, zlib.error):
        return None


def _save_state(ident: str, cells: dict, marks: dict):
    p = _state_file(ident)
    tmp = p.with_suffix(f".{os.getpid()}")
    data = zlib.compress(json.dumps({"cells": cells, "marks": marks}, ensure_ascii=False, separators=(",", ":")).encode(), 1)
    try:
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
    except OSError as e:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise CalcError("history_unwritable", path=str(p), why=e.strerror or str(e)) from None


def _diff(old: dict, new: dict) -> tuple[dict, int]:
    """{sheet: {cell: [before, after]}} for sheets present in both, and the number of changed cells."""
    out, count = {}, 0
    for name in new:
        if name not in old or old[name] == new[name]:
            continue
        a, b, cells = old[name], new[name], {}
        for r in range(max(len(a), len(b))):
            x, y = a[r] if r < len(a) else [], b[r] if r < len(b) else []
            if x == y:
                continue
            for c in range(max(len(x), len(y))):
                v, w = x[c] if c < len(x) else "", y[c] if c < len(y) else ""
                if v != w:
                    count += 1
                    if count <= MAX_CELLS:
                        cells[cell_name(c, r)] = [v, w]
        if cells:
            out[name] = cells
    return out, count


# ---------------------------------------------------------------- recording

def _busy_file() -> pathlib.Path:
    return config.data_dir() / "state" / "busy"


def heal(link) -> None:
    """Finish what a killed process left behind: an open undo step would block the user's Ctrl+Z,
    a locked view would stop repainting. Call only while holding the write lock."""
    try:
        key = _busy_file().read_text()
    except OSError:
        return
    for doc in open_docs(link):
        if _key(link, doc) != key:
            continue
        def clean():
            for _ in range(100):
                if not doc.hasControllersLocked():
                    break
                doc.unlockControllers()
            for _ in range(20):
                try:
                    doc.UndoManager.leaveUndoContext()
                except Exception:
                    break
        link.main(clean)
        log.warning("cleaned up after an interrupted change")
    _busy_file().unlink(missing_ok=True)


def rules_mark(shield) -> str:
    """Identifies the privacy rules in force, see calc_history: old entries show values only under the same rules."""
    return hashlib.sha256(repr(shield.rules).encode()).hexdigest()[:12] if shield.active else ""


def marks_of(doc, shield) -> dict:
    """What is private now, by sheet name, so that it can be told later about contents from today."""
    if not shield.active:
        return {"rules": "", "areas": []}
    names = doc.Sheets.ElementNames
    areas = [[names[a.sheet], a.c0, a.r0, a.c1, a.r1] for a in shield.hidden + shield.pivots + shield.inputs + [p.area for p in shield.percent]]
    return {"rules": rules_mark(shield), "areas": areas, "cells": [[names[s], c, r] for s, c, r in shield.derived.each()]}


def _private(cells: dict, *marks: dict) -> dict:
    """Changed cells that were private at any of these moments: {sheet: [cells]}"""
    out = {}
    for sheet, block in cells.items():
        areas = [Area(0, *a[1:]) for m in marks for a in m["areas"] if a[0] == sheet]
        single = {(x[1], x[2]) for m in marks for x in m.get("cells", ()) if x[0] == sheet}
        hit = [k for k in block if (p := parse_plain(k, 0)) and
               ((p.c0, p.r0) in single or any(a.has(p.c0, p.r0) for a in areas))]
        if hit:
            out[sheet] = hit
    return out


def _undone(doc) -> str | None:
    redo = doc.UndoManager.getAllRedoActionTitles()
    return redo[0] if redo else None


def catch_up(link, doc, j: Journal, shield, reason: str = "edit") -> dict | None:
    """Record what the user changed since the last look. Call only while holding the write lock."""
    saved, new, marks = _load_state(j.ident), _state(doc), marks_of(doc, shield)
    if saved is None:
        _save_state(j.ident, new, marks)
        return None
    old = saved["cells"]
    if old == new:
        if saved["marks"] != marks:
            _save_state(j.ident, new, marks)
        return None
    cells, count = _diff(old, new)
    entry = {"author": "user", "tool": reason, "count": count,
             "rules": marks["rules"] if saved["marks"]["rules"] == marks["rules"] else "changed"}
    if undone := _undone(doc):
        entry["undone"] = undone
    if gone := [n for n in old if n not in new]:
        entry["sheets_gone"] = gone
    if added := [n for n in new if n not in old]:
        entry["sheets_new"] = added
    if count <= MAX_CELLS:
        entry["cells"], entry["private"] = cells, _private(cells, saved["marks"], marks)
    if count > MAX_CELLS or gone or added:
        entry["version"] = versions.save(link, doc, j)
    entry = j.append(**entry)
    _save_state(j.ident, new, marks)
    return entry


def perform(link, doc, shield, tool: str, label: str, fn, area: Area | None = None, params: dict | None = None,
            keep_version: bool = False, versions_only: bool = True):
    """Run a change by Claude with a full record around it.

    With an area its contents before and after are recorded. Without one, whole versions are kept
    before and after, or (versions_only=False) just the cells that turned out different.

    Order: what the user did meanwhile, the intent (with the old contents), the change, the result.
    A crash in the middle leaves the intent behind. If the history cannot be written, nothing changes: when that
    shows only after the change, the change is taken back, and if it cannot be, the error says that it was made.
    """
    heal(link)
    j = start(link, doc)
    first = j.ident not in _session
    catch_up(link, doc, j, shield, "offline" if first else "edit")
    entry = {"author": "claude", "client": client, "tool": tool, "label": label, "rules": rules_mark(shield)}
    if params:
        entry["params"] = params
    whole = keep_version or (area is None and versions_only)
    if first or whole:
        entry["version"] = versions.save(link, doc, j)
    if area is not None:                        # after the version, which takes a while and the user may type meanwhile
        entry["where"] = area_name(doc, area)
        entry["sheet"], entry["at"] = doc.Sheets.getByIndex(area.sheet).Name, cell_name(area.c0, area.r0)
        entry["before"] = contents(doc, area)
        if shield.active:
            entry["private_before"] = _marks(shield, area)
    intent = j.append(phase="intent", **entry)
    _session.add(j.ident)
    busy = _busy_file()
    busy.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    busy.write_text(_key(link, doc))
    try:
        result = fn()
        busy.unlink(missing_ok=True)
    except BaseException as e:
        try:
            doc.hasControllersLocked()              # still connected, so the steps were closed properly
            busy.unlink(missing_ok=True)
        except Exception:
            pass                                    # the connection broke: heal() will finish it
        try:
            j.append(phase="failed", of=intent["id"], author="claude", tool=tool,
                     why=e.key if isinstance(e, CalcError) else type(e).__name__)
        finally:
            raise
    try:
        marks, state, done, after = _finish(link, doc, j, shield, intent, tool, area, whole)
    except BaseException as e:
        _not_recorded(link, doc, j, intent, tool, label, area, entry, e)
        raise
    # our own change is known now; anything else that differs was the user, typing at the same time
    try:
        if area is not None and (saved := _load_state(j.ident)) is not None:
            old = saved["cells"]
            name = doc.Sheets.getByIndex(area.sheet).Name
            _put(old.setdefault(name, []), area, done["after"])
            if _trim(old) != _trim(state):
                _save_state(j.ident, old, marks)
                catch_up(link, doc, j, after)
                return result
        _save_state(j.ident, state, marks)
    except CalcError as e:                      # the change itself is recorded; only the comparison for next time is not
        log.warning("history: %s", e)
    return result


def _finish(link, doc, j: Journal, shield, intent: dict, tool: str, area: Area | None, whole: bool):
    """The result of a change by Claude, up to the line that closes it."""
    done = {"phase": "done", "of": intent["id"], "author": "claude", "tool": tool, "rules": rules_mark(shield)}
    if area is not None:
        done["after"] = contents(doc, area)
        if shield.active:
            done["private_after"] = _marks(shield.renew(), area)
    if whole:
        done["version"] = versions.save(link, doc, j)
    state = _state(doc)
    try:
        after = shield.renew()
    except CalcError:                  # the change broke a privacy rule; nothing is shown until the user looks
        after = shield
    marks = marks_of(doc, after)
    if area is None:
        saved = _load_state(j.ident) or {"cells": {}, "marks": marks}
        cells, count = _diff(saved["cells"], state)
        done["count"] = count
        if count <= MAX_CELLS:
            done["cells"], done["private"] = cells, _private(cells, saved["marks"], marks)
        elif not whole:
            done["version"] = versions.save(link, doc, j)
    j.append(**done)
    return marks, state, done, after


def _not_recorded(link, doc, j: Journal, intent: dict, tool: str, label: str, area: Area | None, entry: dict, e: BaseException):
    """The change is in the workbook, but its record failed (a full disk). Take it back, or raise an error that admits it."""
    from ..write import take_back
    try:
        gone = take_back(link, doc, label, area, entry.get("before"))
    except Exception:
        log.warning("could not take the change back", exc_info=True)
        gone = False
    with contextlib.suppress(CalcError):
        j.append(phase="failed" if gone else "unrecorded", of=intent["id"], author="claude", tool=tool,
                 why=e.key if isinstance(e, CalcError) else type(e).__name__)
    if not gone and isinstance(e, Exception):
        raise CalcError("history_after", why=(e.args_.get("why") or str(e)) if isinstance(e, CalcError) else type(e).__name__) from None


def _marks(shield, a: Area) -> list[str]:
    if not shield.touches(a):
        return []
    return [cell_name(c, r) for r in range(a.r0, a.r1 + 1) for c in range(a.c0, a.c1 + 1) if shield.is_protected(a.sheet, c, r)]


def _put(rows: list[list], a: Area, block: list[list]):
    width = max(max((len(x) for x in rows), default=0), a.c1 + 1)
    for line in rows:
        line += [""] * (width - len(line))
    while len(rows) <= a.r1:
        rows.append([""] * width)
    for i, line in enumerate(block):
        rows[a.r0 + i][a.c0:a.c1 + 1] = line


def _trim(state: dict) -> dict:
    """Without empty cells at the edges, whose number depends on formatting and on what was cleared."""
    out = {}
    for name, rows in state.items():
        short = []
        for line in rows:
            n = len(line)
            while n and line[n - 1] == "":
                n -= 1
            short.append(line[:n])
        while short and not short[-1]:
            short.pop()
        out[name] = short
    return out


_seen: dict[str, tuple[str, dict, dict]] = {}          # RuntimeUID -> (time, contents, marks); only in memory


def since_last(doc, shield) -> dict:
    """Cells that differ from the previous call in this process. Works without a history, and stores nothing."""
    now, marks, key = _state(doc), marks_of(doc, shield), doc.RuntimeUID
    when, old, old_marks = _seen.get(key, (None, None, None))
    _seen[key] = (time.strftime("%H:%M:%S"), now, marks)
    if old is None or old_marks["rules"] != marks["rules"]:
        return {"note": t("changes_first")}
    return {"since": when, **_compare(doc, shield, old, old_marks, now, marks)}


def state_of(doc) -> dict:
    return _state(doc)


def compared(doc, old: dict, shield) -> dict:
    """What a change with an unknown extent really did to the cells."""
    marks = marks_of(doc, shield)
    return _compare(doc, shield, old, marks, _state(doc), marks)


def _compare(doc, shield, old: dict, old_marks: dict, now: dict, marks: dict) -> dict:
    names, hidden = list(now), {doc.Sheets.ElementNames[i] for i in shield.sheets_hidden}
    cells, count = _diff(_trim(old), _trim(now))
    private, shown = _private(cells, old_marks, marks), {}
    for sheet, block in cells.items():
        if sheet in hidden:
            count -= len(block)
            continue
        for cell, pair in block.items():
            if len(shown) >= 200:
                break
            where = area_name(doc, parse_plain(cell, names.index(sheet)))
            shown[where] = ["•••", "•••"] if cell in private.get(sheet, ()) else [
                v["f"] if isinstance(v, dict) else None if v == "" else v for v in pair]
    out = {"cells_before_after": shown}
    if count > len(shown):
        out["cells_total"] = count
    if not shield.active:
        out |= {k: v for k, v in (("sheets_gone", [n for n in old if n not in now]), ("sheets_new", [n for n in now if n not in old])) if v}
    return out


def _file_time(doc) -> int | None:
    path = doc_path(doc)
    try:
        return os.stat(path).st_mtime_ns if path else None
    except OSError:
        return None


def record_save(link, doc, j: Journal, author: str, version: str | None = None) -> None:
    """One line for one save, although every running server notices it. Call only while holding the write lock."""
    version, when = version or versions.save(link, doc, j), _file_time(doc)
    if author == "user":
        last = None
        for e in j.entries():
            if e.get("tool") == "save":
                last = e
        if last and (last["file"] == when if when and last.get("file") else last.get("version") == version):
            return                              # noticed already, or saved by Claude
    j.append(author=author, **({"client": client} if author == "claude" else {}), tool="save", version=version, file=when, rules="")


# ---------------------------------------------------------------- watching the user

def tick(link) -> None:
    """Called every few seconds. Looks closely only when something seems to have changed."""
    if _busy_file().exists() and (f := lock.try_lock("write")):
        try:
            heal(link)
        finally:
            f.close()
    for doc in open_docs(link):
        try:
            j = lookup(link, doc)
            if j is None:
                continue
            u = doc.UndoManager
            titles = u.getAllUndoActionTitles()
            sig = (len(titles), titles[:3], len(u.getAllRedoActionTitles()), doc.isModified(), doc.URL)
            old, clock = _signature.get(j.ident), time.monotonic()
            if (sig == old and clock < _full.get(j.ident, 0)) or clock < _rest.get(j.ident, 0) or is_editing(doc):
                continue
            f = lock.try_lock("write")
            if f is None:
                continue
            try:
                started = time.monotonic()
                catch_up(link, doc, j, privacy.shield_for(doc, link), "edit" if old else "offline")
                if old and old[3] and not doc.isModified() and doc.URL:
                    record_save(link, doc, j, "user")
                cost = time.monotonic() - started
            finally:
                f.close()
            _signature[j.ident] = sig
            _full[j.ident] = time.monotonic() + 60
            _rest[j.ident] = time.monotonic() + 30 * cost
        except CalcError as e:
            log.warning("history: %s", e)


def disk_size() -> int:
    r = journal.root()
    return sum(p.stat().st_size for p in r.rglob("*") if p.is_file()) if r.is_dir() else 0


