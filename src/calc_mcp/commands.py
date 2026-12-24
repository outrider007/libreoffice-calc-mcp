"""Menu commands (.uno:...) run in a hidden second view, so the user's cursor stays where it is.

Only commands from this list. Left out on purpose: whatever opens a dialog (it would wait for the user),
the clipboard, files, macros, windows, and what the user alone should decide."""
from __future__ import annotations

import re
import threading

import uno
from com.sun.star.awt import Rectangle, WindowDescriptor

from .bridge import pv
from .ctx import block
from .errors import CalcError
from .sheets import MAX_COL, MAX_ROW, Area, area_name, from_range_address, get_range, is_editing, parse_plain, used_area
from .write import MAX_OVERWRITE, filled_count

LOOKS = """Bold Italic Underline UnderlineSingle UnderlineDouble UnderlineDotted UnderlineNone Overline Strikeout Shadowed OutlineFont
SuperScript SubScript Grow Shrink Color CharBackColor BackgroundColor SetBorderStyle
NumberFormatStandard NumberFormatDecimal NumberFormatPercent NumberFormatCurrency NumberFormatDate NumberFormatTime
NumberFormatScientific NumberFormatThousands NumberFormatIncDecimals NumberFormatDecDecimals NumberFormatType
CommonAlignLeft CommonAlignHorizontalCenter CommonAlignRight CommonAlignJustified CommonAlignHorizontalDefault
CommonAlignTop CommonAlignVerticalCenter CommonAlignBottom CommonAlignVerticalDefault AlignLeft AlignRight AlignHorizontalCenter AlignBlock
IncrementIndent DecrementIndent WrapText TextdirectionLeftToRight TextdirectionTopToBottom StandardTextAttributes ResetAttributes
ToggleMergeCells MergeCells SplitCell HideRow ShowRow HideColumn ShowColumn
CellProtection TabBgColor SheetRightToLeft ToggleSheetGrid DefinePrintArea AddPrintArea DeletePrintArea
InsertRowBreak InsertColumnBreak DeleteRowbreak DeleteColumnbreak DeleteAllBreaks
ShowNote HideNote ShowAllNotes HideAllNotes ShowPrecedents ShowDependents ClearArrows ClearArrowPrecedents ClearArrowDependents
ShowErrors ShowInvalid ClearArrowsInvalid AutoOutline ClearOutline ShowDetail HideDetail
GroupSparklines UngroupSparklines DeleteSparkline DeleteSparklineGroup Calculate CalculateHard"""
CONTENTS = """FillDown FillUp FillLeft FillRight FillSeries AutoFill ClearContents Delete DeleteNote RemoveHyperlink
ConvertFormulaToValue ToggleRelative InsertCurrentDate InsertCurrentTime Shuffle
ChangeCaseToUpper ChangeCaseToLower ChangeCaseToSentenceCase ChangeCaseToTitleCase ChangeCaseToToggleCase
DataFilterAutoFilter DataFilterRemoveFilter DataFilterHideAutoFilter ClearAutoFilter RecalcPivotTable"""
MOVES = "InsertCellsDown InsertCellsRight InsertCell DeleteCell"
LOOKS, CONTENTS, MOVES = (frozenset(x.split()) for x in (LOOKS, CONTENTS, MOVES))
ALLOWED = LOOKS | CONTENTS | MOVES
OVERWRITES = MOVES - {x for x in MOVES if x.startswith("Insert")} | {x for x in CONTENTS if x.startswith(("Fill", "Clear", "Delete", "Convert", "Auto", "Shuffle"))}
# without these values the command asks in a dialog
NEEDS = {"FillSeries": ("FillDir", "FillCmd", "FillStep"), "InsertCell": ("Flags",), "DeleteCell": ("Flags",), "Delete": ("Flags",),
         "AutoFill": ("EndCell",),
         "TabBgColor": ("TabBgColor",)}
INSTEAD = {"calc_format": "Validation ConditionalFormat FormatCellDialog Freeze CharFontName FontHeight RowHeight ColumnWidth SetOptimalRowHeight SetOptimalColumnWidth",
           "calc_structure": "DataSort SortAscending SortDescending DataFilter Insert Move Remove RenameTable DefineName Group Ungroup DefineDBName InsertRowsBefore InsertRowsAfter "
                             "InsertColumnsBefore InsertColumnsAfter DeleteRows DeleteColumns",
           "calc_object": "InsertObjectChart InsertGraphic InsertAnnotation DataDataPilotRun InsertPivotTable DrawText CheckBox ListBox",
           "calc_file": "Open Save SaveAs ExportTo ExportToPDF ExportDirectToPDF NewDoc AddDirect",
           "calc_undo": "Undo", "calc_find": "SearchDialog SearchResultsDialog"}


def bare(name: str) -> str:
    return re.sub(r"^\.uno:", "", name.strip())


def search(link, query: str) -> dict:
    """Commands whose name or menu text contains all the words."""
    labels = link.create("com.sun.star.frame.UICommandDescription").getByName("com.sun.star.sheet.SpreadsheetDocument")
    words, hits, other = [w for w in query.lower().split() if w], {}, []
    for n in sorted(set(labels.ElementNames) | {".uno:" + c for c in ALLOWED}):
        if not n.startswith(".uno:") or "?" in n:
            continue
        name = bare(n)
        try:
            label = next(p.Value for p in labels.getByName(n) if p.Name == "Label").replace("~", "")
        except Exception:
            label = ""
        if not all(w in f"{name} {label}".lower() for w in words):
            continue
        if name in ALLOWED:
            hits[name] = label + (f" (values: {', '.join(NEEDS[name])})" if name in NEEDS else "")
        elif len(other) < 40:
            tool = next((t for t, names in INSTEAD.items() if name in names.split()), None)
            other.append(f"{name} ({label})" + (f": use {tool}" if tool else ""))
    return {"commands": dict(list(hits.items())[:100]), **({"not_available": other} if other else {})}


def _in_the_way(doc, a: Area, moves: bool, whole: bool):
    """Changing a part of an array formula, or moving merged cells, makes the office show a message
    that only the user can close."""
    u = used_area(doc, a.sheet)
    area = u if whole else Area(a.sheet, a.c0, a.r0, max(a.c1, u.c1), max(a.r1, u.r1)) if moves else a.cross(u)
    if area is None:
        return
    sheet = doc.Sheets.getByIndex(a.sheet)
    corner = sheet.createCursorByRange(sheet.getCellByPosition(a.c0, a.r0))
    corner.collapseToMergedArea()                 # the corner may be a covered cell
    if (moves or whole) and (get_range(doc, area).IsMerged or from_range_address(corner.RangeAddress).size > 1):
        raise CalcError("command_merged")
    for x in get_range(doc, area).queryContentCells(16).RangeAddresses:
        forms = sheet.getCellRangeByPosition(x.StartColumn, x.StartRow, x.EndColumn, x.EndRow).getFormulaArray()
        for r, line in enumerate(forms):
            for c, f in enumerate(line):
                if f.startswith("{="):
                    cur = sheet.createCursorByRange(sheet.getCellByPosition(x.StartColumn + c, x.StartRow + r))
                    cur.collapseToCurrentArray()
                    array = from_range_address(cur.RangeAddress)
                    if array.size > 1 and (moves or array.cross(a) != array):
                        raise CalcError("command_array", where=area_name(doc, array))


def _filled_to(a: Area, end) -> Area:
    """AutoFill: from the range to the cell in EndCell, which can be anywhere."""
    corner = parse_plain(end.strip(), a.sheet) if isinstance(end, str) and re.fullmatch(r"\s*\$?[A-Za-z]{1,3}\$?\d{1,7}\s*", end) else None
    if corner is None:
        raise CalcError("bad_format", what=f"EndCell: {end!r}")
    return Area(a.sheet, min(a.c0, corner.c0), min(a.r0, corner.r0), max(a.c1, corner.c1), max(a.r1, corner.r1))


def _moved(name: str, a: Area) -> Area:
    """The cells that can change place. With InsertCell and DeleteCell it depends on a flag, so the whole sheet."""
    if name == "InsertCellsRight":
        return Area(a.sheet, a.c0, a.r0, MAX_COL, a.r1)
    return Area(a.sheet, a.c0, a.r0, a.c1, MAX_ROW) if name == "InsertCellsDown" else Area(a.sheet, 0, 0, MAX_COL, MAX_ROW)


def check(doc, name: str, args: dict, a: Area, shield) -> str:
    name = bare(name)
    sheet = doc.Sheets.getByIndex(a.sheet)
    if sheet.isProtected():
        raise CalcError("sheet_protected", name=sheet.Name)
    if name not in ALLOWED:
        tool = next((t for t, names in INSTEAD.items() if name in names.split()), None)
        raise CalcError("command_instead" if tool else "command_no", name=name, tool=tool or "")
    if missing := [x for x in NEEDS.get(name, ()) if x not in args]:
        raise CalcError("missing", name=", ".join(missing))
    for k, v in args.items():
        if not re.fullmatch(r"[A-Za-z][\w.]{0,60}", k) or not isinstance(v, (str, int, float, bool)):
            raise CalcError("bad_format", what=f"{k}: {v!r}")
        if isinstance(v, str) and (v.startswith("=") or re.search(r"[a-z]+:", v, re.I) and "://" in v):
            raise CalcError("bad_format", what=f"{k}: {v!r}")
    source, own = a, 0
    if name == "AutoFill":
        a = _filled_to(a, args["EndCell"])
        own = filled_count(doc, source.cross(used_area(doc, a.sheet)) or source)
    if (name in CONTENTS | MOVES or name in ("ResetAttributes", "IncrementIndent", "DecrementIndent")) and not name.startswith(("DataFilter", "ClearAuto", "DeleteNote", "RemoveHyper", "Recalc")):
        _in_the_way(doc, a, name in MOVES, name == "Shuffle")
    if name in OVERWRITES:
        n = filled_count(doc, a.cross(used_area(doc, a.sheet)) or a) - own
        if n > MAX_OVERWRITE:
            raise CalcError("too_much", count=n, limit=MAX_OVERWRITE)
    if shield.active:
        if shield.touches(a) or name in ("ClearOutline", "AutoOutline", "RecalcPivotTable"):
            raise CalcError("privacy_no_move")
        if name in MOVES:
            shield.check_move(a.sheet, _moved(name, a))
        if name in CONTENTS | MOVES:
            shield.check_write(a)
    return name


def _stray(link, before: list, closed: list):
    """Dialogs the command opened. Some wait inside the command itself, so this also runs from the side."""
    for w in _dialogs(link):
        if w not in before:
            closed.append(True)
            w.endDialog(0)                   # never dispose(): that takes the whole office down


def _dialogs(link) -> list:
    kit = link.create("com.sun.star.awt.Toolkit")
    out = []
    for i in range(kit.getTopWindowCount()):
        w = kit.getTopWindow(i)
        if any(x.typeName.endswith("XDialog2") for x in w.getTypes()) and w.isVisible():
            out.append(w)
    return out


@block
def no_dialogs(link, name: str):
    """Closes windows that open during the block and raises, so that the change is taken back."""
    before, closed, finished = _dialogs(link), [], threading.Event()

    def guard():
        while not finished.wait(1.0):
            try:
                link.main(lambda: finished.is_set() or _stray(link, before, closed))
            except Exception:
                return
    threading.Thread(target=guard, daemon=True).start()
    try:
        yield
    finally:
        finished.set()
        _stray(link, before, closed)
        if closed:
            raise CalcError("command_dialog", name=name)


def run(link, doc, name: str, args: dict, a: Area) -> dict:
    """Runs inside undo_step in the office's main thread."""
    if is_editing(doc):
        raise CalcError("user_is_editing", cell="")
    user = doc.CurrentController.Frame.ContainerWindow
    had_keyboard = user.isActive()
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
        view.attachFrame(frame)
        view.setActiveSheet(doc.Sheets.getByIndex(a.sheet))
        view.select(get_range(doc, a))
        with no_dialogs(link, name):
            link.create("com.sun.star.frame.DispatchHelper").executeDispatch(
                frame, ".uno:" + name, "", 0, tuple(pv(k, v) for k, v in args.items()))
    finally:
        frame.close(True)
        if had_keyboard:                     # the hidden view took it; without this the user's next letters are lost
            user.setFocus()
    return {"command": name}

