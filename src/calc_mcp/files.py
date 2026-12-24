"""Opening, saving and exporting workbooks. Only inside the folders from the user's settings."""
from __future__ import annotations

import collections
import csv
import io
import os
import pathlib
import subprocess
import tempfile

import uno

from . import config, privacy
from .bridge import pv
from .errors import CalcError
from .history import track, versions
from .i18n import t
from .sheets import doc_name, doc_path, is_editing, load, open_docs

OPEN = {".ods", ".ots", ".fods", ".xlsx", ".xlsm", ".xls", ".csv", ".tsv"}
SAVE = {".ods": "calc8", ".xlsx": "Calc MS Excel 2007 XML"}
EXPORT = {".pdf": "calc_pdf_Export", ".csv": "Text - txt - csv (StarCalc)"}


def folders(cfg: config.Config) -> list[pathlib.Path]:
    """The allowed folders; without a setting the user's Documents folder."""
    if cfg.folders:
        return cfg.folder_paths()
    try:
        d = subprocess.run(["xdg-user-dir", "DOCUMENTS"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        d = ""
    p = pathlib.Path(d or "~/Documents").expanduser().resolve()
    return [p] if p != pathlib.Path.home().resolve() else []


def allowed(path: str, kinds) -> pathlib.Path:
    """The full path, if it is in an allowed folder and of one of these kinds."""
    cfg = config.load()
    p = pathlib.Path(path).expanduser()
    places = folders(cfg)
    if not p.is_absolute():
        if not places:
            raise CalcError("folder", path=str(p), folders="—")
        p = places[0] / p
    p = p.resolve()                              # follows links, so a link cannot lead outside
    own = [config.data_dir().resolve(), config.path().parent.resolve()]
    if not any(p.is_relative_to(d) for d in places) or any(p.is_relative_to(d) for d in own):
        raise CalcError("folder", path=str(p), folders=", ".join(map(str, places)))
    if p.suffix.lower() not in kinds:
        raise CalcError("file_kind", path=p.name, kinds=", ".join(sorted(kinds)))
    return p


def new(link) -> dict:
    d = load(link, "private:factory/scalc")
    return {"opened": doc_name(d)}


def _separator(start: bytes) -> str:
    """The one that cuts the lines into the same number of columns. Counting characters is not enough: 10,5;20,25 has more
    commas than semicolons. When more of them fit, a comma is the least likely, because it is also a decimal point."""
    text = start.decode("latin-1")
    if len(start) == 65536:
        text = text.rpartition("\n")[0] or text            # the last line is cut
    best, score = ",", 0.0
    for sep in "\t;,":
        try:
            widths = [len(x) for x in csv.reader(io.StringIO(text, newline=""), delimiter=sep) if x]
        except csv.Error:
            continue
        usual = collections.Counter(widths).most_common(1)[0][0] if widths else 1
        if usual > 1 and (now := widths.count(usual) / len(widths)) > score:
            best, score = sep, now
    return best


def open_file(link, path: str) -> dict:
    p = allowed(path, OPEN)
    for d in open_docs(link):                    # opening twice would create a second, separate copy
        q = doc_path(d)
        if q and os.path.exists(q) and p.exists() and os.path.samefile(p, q):
            return {"already_open": str(p)}
    if not p.is_file():
        raise CalcError("no_file", path=str(p))
    args = [pv("MacroExecutionMode", 0), pv("UpdateDocMode", 0)]
    if p.suffix.lower() in (".csv", ".tsv"):
        with p.open("rb") as f:
            sep = _separator(f.read(65536))
        args += [pv("FilterName", EXPORT[".csv"]), pv("FilterOptions", f"{ord(sep)},34,76,1")]
    d = load(link, p.as_uri(), *args)
    if d is None:
        raise CalcError("no_file", path=str(p))
    return {"opened": doc_name(d), "path": str(p)}


def open_version(link, doc, journal, name: str) -> str:
    """A stored version as a new, unnamed workbook. It keeps the title and counts as a branch of the original (like Save as),
    so privacy rules apply to it too, also those given by a path."""
    data = versions.load(journal, name)
    stream = link.create("com.sun.star.io.SequenceInputStream", uno.ByteSequence(data))
    copy = load(link, "private:stream", pv("InputStream", stream), pv("FilterName", "calc8"), pv("AsTemplate", True),
                pv("MacroExecutionMode", 0), pv("UpdateDocMode", 0))
    if copy is None:
        raise CalcError("copy_failed")
    try:
        link.main(lambda: copy.setTitle(doc_name(doc)))
        track.branch(link, doc, copy)
    except BaseException:
        link.main(lambda: copy.close(True))      # without the link nobody would know that it has private cells
        raise
    return copy.Title


def _refuse_private(doc, shield, p: pathlib.Path, same_rules: bool):
    """Files on disk can be read by other tools, so private contents leave only in a workbook the rules still cover."""
    if not shield.active:
        return
    cfg = config.load()
    if not same_rules or not all(privacy.rule_matches(r, p.name, str(p)) for r in shield.rules):
        raise CalcError("privacy_export", path=p.name)


def save_as(link, doc, shield, path: str, copy: bool) -> dict:
    p = allowed(path, SAVE)
    _refuse_private(doc, shield, p, True)
    if p.exists():
        raise CalcError("file_exists", path=str(p))
    if is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    p.parent.mkdir(parents=True, exist_ok=True)
    args = (pv("FilterName", SAVE[p.suffix.lower()]), pv("Overwrite", False))
    link.main(lambda: doc.storeToURL(p.as_uri(), args) if copy else doc.storeAsURL(p.as_uri(), args))
    if not copy and (j := track.lookup(link, doc)):        # the history follows the new name
        track.record_save(link, doc, j, "claude")
    return {"saved": str(p), **_warn(doc, p)}


def save(link, doc) -> dict:
    """Over the original file."""
    if not doc.URL:
        raise CalcError("never_saved")
    p = allowed(doc_path(doc) or "", set(SAVE) | {".csv", ".tsv", ".xls", ".fods"})
    if doc.isReadonly():
        raise CalcError("read_only", path=str(p))
    if is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    j = track.start(link, doc)
    version = versions.save(link, doc, j)
    link.main(doc.store)
    track.record_save(link, doc, j, "claude", version)
    return {"saved": str(p), "version": version, **_warn(doc, p)}


def _warn(doc, p: pathlib.Path) -> dict:
    if p.suffix.lower() == ".ods":
        return {}
    lost = [t("lost_macros")] if doc.BasicLibraries.ElementNames != ("Standard",) or \
        (doc.BasicLibraries.hasByName("Standard") and doc.BasicLibraries.getByName("Standard").ElementNames) else []
    return {"warning": t("other_format", kind=p.suffix[1:], more=" ".join(lost))}


def export(link, doc, shield, path: str, area=None) -> dict:
    p = allowed(path, EXPORT)
    _refuse_private(doc, shield, p, False)
    if p.exists():
        raise CalcError("file_exists", path=str(p))
    p.parent.mkdir(parents=True, exist_ok=True)
    kind = p.suffix.lower()
    if kind == ".pdf":
        from .sheets import get_range
        data = (pv("Selection", get_range(doc, area)),) if area else ()
        args = (pv("FilterName", EXPORT[kind]), pv("FilterData", uno.Any("[]com.sun.star.beans.PropertyValue", data)))
    else:
        number = (area.sheet if area else doc.CurrentController.ActiveSheet.RangeAddress.Sheet) + 1
        args = (pv("FilterName", EXPORT[kind]), pv("FilterOptions", f"59,34,76,1,,0,false,true,false,false,false,{number}"))
    # The office overwrites without asking, and with one sheet it adds its name to the file name, so it writes into an
    # empty private folder first.
    with tempfile.TemporaryDirectory(prefix="calc-mcp-") as d:
        link.main(lambda: doc.storeToURL((pathlib.Path(d) / p.name).as_uri(), args))
        made = list(pathlib.Path(d).iterdir())
        if len(made) != 1:
            raise CalcError("copy_failed")
        data = made[0].read_bytes()
    if kind == ".csv" and area:
        data = _cut(data, area)
    _create(p, data)
    return {"exported": str(p)}


def _cut(data: bytes, a) -> bytes:
    """Only some columns and rows of a sheet exported as CSV; the filter itself always writes the sheet from A1."""
    out = io.StringIO(newline="")
    rows = list(csv.reader(io.StringIO(data.decode("utf-8"), newline=""), delimiter=";"))[a.r0:a.r1 + 1]
    csv.writer(out, delimiter=";", lineterminator="\n").writerows(x[a.c0:a.c1 + 1] for x in rows)
    return out.getvalue().encode("utf-8")


def _create(p: pathlib.Path, data: bytes):
    """A new file; an existing one is never touched, not even when it appeared just now."""
    try:
        f = open(p, "xb")
    except FileExistsError:
        raise CalcError("file_exists", path=str(p)) from None
    try:
        with f:
            f.write(data)
    except OSError:
        p.unlink(missing_ok=True)                # a cut file would pass for a good one
        raise
