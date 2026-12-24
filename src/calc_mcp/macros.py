"""Macros in the workbook (Basic, Python) and in the user's office (Basic, only our own library).

A macro can do whatever the user's account can. Writing and running is off until the user turns it on in
the settings, each run is confirmed by the user, and neither works while a workbook with privacy rules is open."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
import threading

import uno

from . import config, privacy, syntax
from .errors import CalcError
from .i18n import t
from .sheets import doc_name, doc_path, front, open_docs

log = logging.getLogger("calc_mcp")

OWN = "Claude"                       # the only library we touch in the user's office
TEMP = "ClaudeRun"                   # begins the names of what exists only while a macro runs
RUN_SECONDS = 30
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,60}")
_PY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,60}\.py")
_known: dict[str, dict] = {}         # code -> what the syntax check said


def allowed(link) -> None:
    if not config.load().macros:
        raise CalcError("macros_off", path=str(config.path()))
    if any(privacy.shield_for(d, link).active for d in open_docs(link)):       # a macro sees every open workbook
        raise CalcError("macros_private")


# ---------------------------------------------------------------- where they are

def _office(link):
    return link.ctx.ServiceManager.createInstanceWithContext("com.sun.star.script.ApplicationScriptLibraryContainer", link.ctx)


def _basic(link, doc, place: str) -> dict:
    """{"Library.Module": code}"""
    box, out = doc.BasicLibraries if place == "workbook" else _office(link), {}
    for lib in box.ElementNames:
        if place == "office" and lib != OWN:
            continue
        if box.hasByName(lib) and hasattr(box, "isLibraryPasswordProtected") and box.isLibraryPasswordProtected(lib) \
                and not box.isLibraryPasswordVerified(lib):
            continue
        if not box.isLibraryLoaded(lib):
            box.loadLibrary(lib)
        modules = box.getByName(lib)
        out |= {f"{lib}.{m}": modules.getByName(m) for m in modules.ElementNames if m != TEMP}
    return out


def _folder(link, doc):
    """Access to the workbook's inner files, and the address of its Python macros. The way the office itself
    does it; opening the storage directly fails while a script provider holds it."""
    content = link.create("com.sun.star.frame.TransientDocumentsDocumentContentFactory").createDocumentContent(doc)
    return link.create("com.sun.star.ucb.SimpleFileAccess"), content.getIdentifier().getContentIdentifier() + "/Scripts/python"


def _python(link, doc) -> dict:
    """{"file.py": code}"""
    files, base = _folder(link, doc)
    if not files.exists(base):
        return {}
    out = {}
    for name in (x.rsplit("/", 1)[-1] for x in files.getFolderContents(base, False)):
        if _PY.fullmatch(name) and not name.startswith(TEMP):
            stream, data = files.openFileRead(f"{base}/{name}"), b""
            while (part := stream.readBytes(None, 65536))[0]:
                data += part[1].value
            stream.closeInput()
            out[name] = data.decode("utf-8", "replace")
    return out


def _all(link, doc, place: str) -> dict:
    return _basic(link, doc, place) | (_python(link, doc) if place == "workbook" else {})


def _procedures(name: str, code: str) -> list[str]:
    if name.endswith(".py"):
        return re.findall(r"^def ([A-Za-z]\w*)\s*\(", code, re.M)
    return [m[2] for m in syntax.PROCEDURE.finditer(code)]


def listing(link, doc) -> dict:
    out = {}
    for place in ("workbook", "office"):
        if found := link.main(lambda: _all(link, doc, place)):
            out[place] = {n: _procedures(n, code) for n, code in found.items()}
    return out or {"note": t("macros_none")}


def _full(name: str, place: str) -> str:
    """Module1 -> Standard.Module1 (in the office: Claude.Module1)"""
    if _PY.fullmatch(name):
        if place == "office" or name.startswith(TEMP):
            raise CalcError("macro_name", name=name)
        return name
    lib, _, module = name.rpartition(".")
    lib = lib or ("Standard" if place == "workbook" else OWN)
    if not _NAME.fullmatch(lib) or not _NAME.fullmatch(module) or module == TEMP or (place == "office" and lib != OWN):
        raise CalcError("macro_name", name=name)
    return f"{lib}.{module}"


def read(link, doc, name: str, place: str) -> dict:
    full, found = _full(name, place), link.main(lambda: _all(link, doc, place))
    if full not in found:
        raise CalcError("no_table", name=name, names=", ".join(found))
    return {"module": full, "code": found[full][:100_000]}


# ---------------------------------------------------------------- writing

def compile_check(modules: dict) -> None:
    """Raises when the code has a mistake in its syntax. Slow (about a second); call it without the write lock."""
    todo = {}
    for name, code in modules.items():
        if name.endswith(".py"):
            try:
                compile(code, name, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as e:
                raise CalcError("macro_syntax", where=f"{name}: {e}") from None
        elif code not in _known:
            todo[name] = code
    if todo:
        try:
            p = subprocess.run([sys.executable, "-I", syntax.__file__], input=json.dumps(todo).encode(), capture_output=True, timeout=30)
            bad = json.loads(p.stdout)
        except (subprocess.TimeoutExpired, OSError) as e:
            log.error("syntax check: %s", type(e).__name__)
            raise CalcError("macro_check") from None
        except ValueError:
            log.error("syntax check: %s", p.stderr.decode(errors="replace")[-2000:])
            raise CalcError("macro_check") from None
        for name, code in todo.items():
            _known[code] = bad.get(name, [])
    for name, code in modules.items():
        if wrong := _known.get(code):
            raise CalcError("macro_syntax", where=f"{name}: " + ", ".join(
                t("macro_unfinished", name=n, end=end) if end else n for n, end in wrong))


def write(link, doc, name: str, code: str, place: str) -> dict:
    """Inside undo_step in the main thread. An empty code deletes the module."""
    full = _full(name, place)
    before = _all(link, doc, place).get(full)
    if not code and before is None:
        raise CalcError("no_table", name=name, names="")
    if full.endswith(".py"):
        files, base = _folder(link, doc)
        if code:
            if not files.exists(base):
                files.createFolder(base)
            stream = link.create("com.sun.star.io.SequenceInputStream", uno.ByteSequence(code.encode()))
            files.writeFile(f"{base}/{full}", stream)
        else:
            files.kill(f"{base}/{full}")
        doc.setModified(True)
    else:
        lib, module = full.split(".")
        box = doc.BasicLibraries if place == "workbook" else _office(link)
        if not box.hasByName(lib):
            box.createLibrary(lib)
        if not box.isLibraryLoaded(lib):
            box.loadLibrary(lib)
        modules = box.getByName(lib)
        if not code:
            modules.removeByName(module)
        elif before is None:
            modules.insertByName(module, code)
        else:
            modules.replaceByName(module, code)
        if place == "office":
            box.storeLibraries()
        else:
            doc.setModified(True)
    out = {"module": full, "procedures": _procedures(full, code), **({"before": before} if before is not None else {})}
    if place == "workbook" and (path := doc_path(doc)) and not path.lower().endswith((".ods", ".ots")):
        out["warning"] = t("macro_format")
    return out


# ---------------------------------------------------------------- running

def find(link, doc, name: str, place: str) -> tuple[str, str, dict]:
    """(module, procedure, modules that have to compile); name is Module1.Main or file.py$function"""
    if "$" in name:
        module, _, what = name.partition("$")
    else:
        module, _, what = name.rpartition(".")
    if not module or not _NAME.fullmatch(what):
        raise CalcError("macro_name", name=name)
    full, found = _full(module, place), link.main(lambda: _all(link, doc, place))
    if full not in found or what.lower() not in (p.lower() for p in _procedures(full, found[full])):
        raise CalcError("no_table", name=name, names=", ".join(f"{m}{'$' if m.endswith('.py') else '.'}{p}" for m, c in found.items()
                                                                for p in _procedures(m, c)))
    if full.endswith(".py"):
        return full, what, {full: found[full]}
    return full, what, {m: c for m, c in found.items() if not m.endswith(".py")}


def ready(link, doc, place: str) -> None:
    if not doc.AllowMacroExecution:
        raise CalcError("macros_blocked", name=doc_name(doc))
    if place == "office":
        now = front(link, open_docs(link))
        if now is None or now.RuntimeUID != doc.RuntimeUID:             # ThisComponent would be another workbook
            raise CalcError("macro_front", name=doc_name(doc))


def _wrapper(full: str, what: str, code: str) -> str:
    """Catches mistakes in the macro; without it they would open a window over the user's work."""
    m = next(m for m in syntax.PROCEDURE.finditer(code) if m[2].lower() == what.lower())
    module = full.split(".")[1]              # with the library it would mean the one of the office
    call = f"r = {module}.{what}()" if m[1].lower() == "function" else f"{module}.{what}"
    return f"""Function Go
Dim r
On Error GoTo wrong
{call}
Go = Array("ok", r)
Exit Function
wrong:
Go = Array("error", Err, Error$)
End Function
"""


def run(link, doc, full: str, what: str, code: str, place: str) -> dict:
    """Inside undo_step in the main thread. Mistakes raise, so that the changes are taken back."""
    place_name, finished, stopped = "document" if place == "workbook" else "application", threading.Event(), []
    provider = doc.getScriptProvider() if place == "workbook" else link.ctx.getValueByName(
        "/singletons/com.sun.star.script.provider.theMasterScriptProviderFactory").createScriptProvider("user")

    def guard():                                  # Basic lets others in while it runs; Python does not
        while not finished.wait(RUN_SECONDS):
            stopped.append(True)
            try:
                link.create("com.sun.star.frame.DispatchHelper").executeDispatch(doc.CurrentController.Frame, ".uno:BasicStop", "", 0, ())
            except Exception:
                return
    remove = None
    try:
        if full.endswith(".py"):
            # under a name of its own: the office would go on running an older code it remembers for the name
            files, base = _folder(link, doc)
            copy = f"{TEMP}{hashlib.sha256(code.encode()).hexdigest()[:16]}.py"
            files.writeFile(f"{base}/{copy}", link.create("com.sun.star.io.SequenceInputStream", uno.ByteSequence(code.encode())))

            def remove():
                files.kill(f"{base}/{copy}")
            try:
                result = provider.getScript(f"vnd.sun.star.script:{copy}${what}?language=Python&location=document").invoke((), (), ())[0]
            except Exception as e:
                raise CalcError("macro_failed", why=str(e).strip()[:600].replace(copy, full)) from None
            return {"ran": f"{full}${what}", "result": _plain(result)}
        lib = full.split(".")[0]
        modules = (doc.BasicLibraries if place == "workbook" else _office(link)).getByName(lib)

        def remove():
            if modules.hasByName(TEMP):
                modules.removeByName(TEMP)
        remove()
        modules.insertByName(TEMP, _wrapper(full, what, code))
        threading.Thread(target=guard, daemon=True).start()
        uri = f"vnd.sun.star.script:{lib}.{TEMP}.Go?language=Basic&location={place_name}"
        result = provider.getScript(uri).invoke((), (), ())[0]
        if stopped or not result:
            raise CalcError("macro_stopped", seconds=RUN_SECONDS)
        if result[0] == "error":
            raise CalcError("macro_failed", why=f"{result[2]} ({result[1]}), {full}.{what}.")
        return {"ran": f"{full}.{what}", "result": _plain(result[1])}
    finally:
        finished.set()
        if remove:
            remove()


def _plain(v, depth: int = 0):
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return v[:10_000]
    if isinstance(v, tuple) and depth < 3:
        return [_plain(x, depth + 1) for x in v[:500]]
    return f"<{type(v).__name__}>"
