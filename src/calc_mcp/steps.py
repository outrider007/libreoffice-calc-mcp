"""calc_uno: a list of get / set / call steps on the objects of one workbook.

Not a way to run code. It starts only from the workbook, a sheet or a range, every object met on the way must
be a part of a document (never a window, storage, stream, script provider ...), and names that reach out are refused."""
from __future__ import annotations

import collections
import re

import uno

from . import system
from .errors import CalcError
from .formulas import outside_files
from .history import track
from .privacy import private_file
from .write import MAX_OVERWRITE, reaches_outside

PARTS = ("sheet.", "table.", "drawing.", "chart.", "chart2.", "text.", "style.", "util.NumberFormat", "form.component.", "form.binding.",
         "graphic.Graphic", "document.LinkTarget")
MADE = ("drawing.", "chart.", "style.", "table.Cell", "sheet.SheetCellRange", "sheet.TableConditional", "text.TextField.URL",
        "text.TextField.Date", "text.TextField.Time", "text.TextField.SheetName", "form.component.")
NOT_MADE = re.compile(r"OLE2|Plugin|Applet|Media|DatabaseForm|CommandButton|ImageButton|FileControl|FrameShape", re.I)
PLAIN = {"com.sun.star.container." + x for x in ("XIndexAccess", "XNameAccess", "XEnumeration", "XEnumerationAccess", "XElementAccess")}
NEVER = re.compile(r"X(Frame|Controller|Storage|Stream|InputStream|OutputStream|ComponentContext|ComponentLoader|ScriptProvider\w*|"
                   r"Window\d?|Dispatch\w*|Connection|Desktop\d?|LibraryContainer\d?|UndoManager)$")
MODEL = {"Sheets", "NamedRanges", "DatabaseRanges", "StyleFamilies", "NumberFormats", "NullDate", "CharLocale", "DrawPages",
         "ColumnLabelRanges", "RowLabelRanges", "IsIterationEnabled", "IterationCount", "IterationEpsilon", "IgnoreCase", "MatchWholeCell",
         "RegularExpressions", "Wildcards", "CalcAsShown", "LookUpLabels", "DefaultTabStop", "StandardDecimals", "RuntimeUID",
         "createInstance", "createInstanceWithArguments", "calculate", "calculateAll", "consolidate", "createConsolidationDescriptor"}
MODEL |= {"get" + x for x in MODEL if x[0].isupper()} | {"is" + x for x in ("AutomaticCalculationEnabled",)}
DENIED = re.compile(r"^(apply$|store|load|save|print|connect|attach|dispose|close|lock|unlock|add\w*Listener|remove\w*Listener|link|unprotect|"
                    r"insertDocument|insertTransferable|initialize|execute|query(Interface|Adapter)|get(Types|Implementation\w*)$|setData(Array)?$|setFormulaArray$|setTokens|"
                    r"setSource(Name|URL)|\w*Descriptions$|getData$|Data$|importXML|exportXML|update|seek|write|read|submit|reload|refresh|\w*Import(?!ant)|\w*Script|\w*URL$|"
                    r"(get|set)?(CurrentController|Controllers?|Parent|Args|ScriptProvider|ScriptContainer|\w*Libraries|DocumentStorage|"
                    r"DocumentSubStorage\w*|UndoManager|Events|XForms\w*|\w*Links|LinkURL|\w*GraphicURL|\w*BitmapURL|URL|Tokens|DataArray|FormulaArray|"
                    r"ScriptEvents?|\w*Macro\w*|DataSource\w*|Command\w*|ServiceName|ServiceManager)$)", re.I)
READ_ANYWAY = re.compile(r"^(get)?(DataArray|FormulaArray)$")
STRUCT = re.compile(r"com\.sun\.star\.(awt|table|sheet|util|lang|beans|drawing|chart|chart2|text|style)\.[A-Z]\w+$")
OUTSIDE = re.compile(r"^\s*(file|vnd\.[\w.-]+|macro|service|private|\.uno|slot|javascript|data|ftp|sftp|smb|dav|webdav)s?:", re.I)
INSIDE = re.compile(r"\b(file|smb|dav|webdav|ftp|sftp|vnd\.[\w.-]+)s?:/|'[^']*'#", re.I)      # a link to a file inside a longer text
FORMULAISH = re.compile(r"formula|content|addNew|expression", re.I)
MAX_STEPS, MAX_TEXT = 200, 40_000


def _no(what) -> CalcError:
    return CalcError("uno_denied", what=str(what)[:120])


def _is_object(v) -> bool:
    return hasattr(v, "getTypes") or type(v).__name__ == "pyuno"


def vet(v):
    """An object may be used only when it is a part of a document."""
    if not _is_object(v):
        return v
    try:
        types = {x.typeName for x in v.getTypes()}
    except Exception:
        raise _no("object") from None
    names = tuple(v.getSupportedServiceNames()) if "com.sun.star.lang.XServiceInfo" in types else ()
    if any(NEVER.search(x) for x in types):
        raise _no(names[:1] or "object")
    if names:
        if "com.sun.star.sheet.SolverSettings" in names:         # solving without a model kills the office
            raise _no(names[0])
        if not any(n.startswith(("com.sun.star." + p, "stardiv.one.Text.")) for n in names for p in PARTS):
            raise _no(names[0])
    elif not types & PLAIN:
        raise _no("object")
    return v


class Machine:
    def __init__(self, doc, start: dict, added: list):
        self.doc, self.things = doc, dict(start)
        self.added = added

    def _text(self, v: str, name: str, external: bool = False) -> str:
        if OUTSIDE.match(v) or INSIDE.search(v) or system.foreign(v):
            raise _no(v)
        if v.startswith("=") or FORMULAISH.search(name):
            f = "=" + v.lstrip("=")
            if reaches_outside(f) or system.foreign(f):
                raise CalcError("external_formula")
            if any(private_file(x, self.doc) for x in outside_files(f)):
                raise CalcError("external_private")
        return v

    def value(self, v, name: str = ""):
        if isinstance(v, str):
            if re.fullmatch(r"\$[A-Za-z_]\w*", v):
                if v[1:] not in self.things:
                    raise CalcError("uno_unknown", name=v)
                return self.things[v[1:]]
            return self._text(v, name)
        if v is None or isinstance(v, (bool, int, float)):
            return v
        if isinstance(v, list):
            return tuple(self.value(x, name) for x in v)
        if isinstance(v, dict) and len(v) == 1 or isinstance(v, dict) and set(v) == {"struct", "values"}:
            if "struct" in v:
                if not STRUCT.match(str(v["struct"])):
                    raise _no(v["struct"])
                s = uno.createUnoStruct(v["struct"])
                for k, x in (v.get("values") or {}).items():
                    setattr(s, k, self.value(x, name))
                return s
            if "enum" in v and isinstance(v["enum"], list) and len(v["enum"]) == 2 and STRUCT.match(str(v["enum"][0])):
                return uno.Enum(*v["enum"])
            if "any" in v and isinstance(v["any"], list) and len(v["any"]) == 2:
                return uno.Any(v["any"][0], self.value(v["any"][1], name))
            if "text" in v and isinstance(v["text"], str):           # a text that begins with $
                return self._text(v["text"], name)
        raise CalcError("bad_format", what=str(v)[:100])

    def _member(self, on, name: str, reading: bool):
        if not re.fullmatch(r"[A-Za-z]\w*", name) or (DENIED.match(name) and not (reading and READ_ANYWAY.match(name))):
            raise _no(name)
        if on is self.doc and name not in MODEL:
            raise _no(name)

    def step(self, s: dict):
        if not isinstance(s, dict) or set(s) - {"on", "get", "set", "value", "call", "args", "as", "inspect"} or \
                sum(k in s for k in ("get", "set", "call", "inspect")) != 1:
            raise CalcError("uno_step", what=str(s)[:120])
        name = str(s.get("on", "$doc"))
        if not name.startswith("$") or name[1:] not in self.things:
            raise CalcError("uno_unknown", name=name)
        on = self.things[name[1:]]
        if not _is_object(on):
            raise CalcError("uno_unknown", name=name)
        if "inspect" in s:
            return sorted(x for x in dir(on) if not DENIED.match(x) and (on is not self.doc or x in MODEL))
        if "get" in s:
            self._member(on, s["get"], True)
            out = getattr(on, s["get"])
            if callable(out) and not _is_object(out):
                raise CalcError("uno_step", what=f"{s['get']}: call")
        elif "set" in s:
            self._member(on, s["set"], False)
            setattr(on, s["set"], self.value(s.get("value"), s["set"]))
            return None
        else:
            what, args = s["call"], s.get("args") or []
            self._member(on, what, True)
            if what.startswith("createInstance"):
                made = str(args[0]) if args else ""
                if not any(made.startswith("com.sun.star." + p) for p in MADE) or NOT_MADE.search(made):
                    raise _no(made)
            if what in ("getPropertyValue", "setPropertyValue") and args:
                self._member(on, str(args[0]), what.startswith("get"))
            if what in ("setPropertyValues", "getPropertyValues"):
                raise _no(what)
            if what in ("removeByName", "removeByIndex", "replaceByName") and hasattr(on, "getTypes") and \
                    any(x.typeName.endswith(("XSpreadsheets", "XSpreadsheets2")) for x in on.getTypes()):
                raise CalcError("command_instead", name=what, tool="calc_destructive")
            named = f"{what} {args[0]}" if what == "setPropertyValue" and args else what
            out = getattr(on, what)(*[self.value(x, named) for x in args])
            if what == "add" and hasattr(on, "getTypes") and any(re.search(r"drawing\.X(Shapes\d?|DrawPage)$", x.typeName) for x in on.getTypes()):
                self.added.append((on, self.value(args[0], named)))
        vet(out)
        if "as" in s:
            if not re.fullmatch(r"[A-Za-z_]\w*", str(s["as"])) or s["as"] in ("doc", "sheet", "range"):
                raise CalcError("uno_step", what=str(s["as"]))
            self.things[s["as"]] = out
            return None if _is_object(out) else self.show(out)
        return self.show(out)

    def show(self, v, depth: int = 0):
        if v is None or isinstance(v, (bool, int, float, str)):
            return v
        if isinstance(v, (tuple, list)):
            return [self.show(x, depth + 1) for x in v[:2000]] if depth < 4 else "…"
        if _is_object(v):
            vet(v)
            return {"object": list(v.getSupportedServiceNames())[:3] if hasattr(v, "getSupportedServiceNames") else "collection"}
        if isinstance(v, uno.Enum):
            return v.value
        inner = getattr(v, "__dict__", {}).get("value")
        if inner is not None and depth < 4:
            return {k: self.show(getattr(v, k), depth + 1) for k in dir(inner) if not k.startswith("_")}
        return str(v)[:200]


def tally(doc) -> collections.Counter:
    """How many times each value stands in the workbook; formulas are only counted, because moving rewrites them."""
    return collections.Counter("=" if isinstance(v, dict) else v for rows in track.state_of(doc).values() for line in rows for v in line if v != "")


def check_loss(before: collections.Counter, doc):
    """The steps can clear and overwrite in many ways, so what counts is the result: contents that are nowhere any more."""
    lost = (before - tally(doc)).total()
    if lost > MAX_OVERWRITE:
        raise CalcError("too_much", count=lost, limit=MAX_OVERWRITE)


def remove(doc, added: list):
    """After a failure and its undo: LibreOffice does not record adding a shape, so undo has left it there."""
    doc.UndoManager.lock()
    try:
        for page, shape in reversed(added):
            try:
                page.remove(shape)
            except Exception:
                pass                             # a later step has removed it
    finally:
        doc.UndoManager.unlock()


def run(doc, start: dict, steps: list, added: list) -> dict:
    """Runs inside undo_step in the office's main thread."""
    if not isinstance(steps, list) or not 0 < len(steps) <= MAX_STEPS:
        raise CalcError("uno_step", what=f"1–{MAX_STEPS}")
    m, out = Machine(doc, start, added), []
    for i, s in enumerate(steps):
        try:
            r = m.step(s)
        except CalcError as e:
            raise CalcError("uno_failed", number=i + 1, why=str(e)) from None
        except Exception as e:
            raise CalcError("uno_failed", number=i + 1, why=f"{type(e).__name__}: {str(e)[:300]}") from None
        if r is not None:
            out.append({"step": i + 1, "result": r})
    while out and len(str(out)) > MAX_TEXT:
        out[-1] = {"step": out[-1]["step"], "result": "… too long"} if len(out) == 1 else out[-1]
        if len(out) == 1:
            break
        out.pop()
    return {"results": out}
