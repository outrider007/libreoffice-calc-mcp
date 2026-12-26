"""Does Basic code compile? Asked in a separate LibreOffice without windows and with an empty profile.

In the user's office a mistake in the code opens a window that only the user can close. Here nothing is shown.
The code itself never runs, only an added function that returns 1. Runs as a program of its own
(stdin: {module: code}, stdout: {module: [[procedure that does not compile, its missing end or ""]]}) and imports nothing from calc_mcp."""
import ctypes
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

PROCEDURE = re.compile(r"^[ \t]*(?:(?:public|private|static)[ \t]+)*(sub|function|property[ \t]+(?:get|let|set))[ \t]+(\w+).*?"
                       r"^[ \t]*end[ \t]+(?:sub|function|property)\b[^\n]*$", re.I | re.M | re.S)
START = re.compile(r"^[ \t]*(?:(?:public|private|static)[ \t]+)*(sub|function|property)[ \t]+(?:(?:get|let|set)[ \t]+)?(\w+)", re.I)
END = re.compile(r"^[ \t]*end[ \t]+(?:sub|function|property)\b|:[ \t]*end[ \t]+(?:sub|function|property)\b", re.I)
CHECK = "Claude_check_"


def unfinished(code: str) -> list:
    """Procedures without their End, as [name, what is missing]."""
    found, open_ = [], None
    for line in code.splitlines():
        if m := START.match(line):
            if open_:
                found.append(open_)
            open_ = [m[2], f"End {m[1].capitalize()}"]
        if END.search(line):
            open_ = None
    return found + ([open_] if open_ else [])


def _compiles(doc, lib, code: str) -> bool:
    if lib.hasByName("M"):
        lib.removeByName("M")
    lib.insertByName("M", f"{code}\nFunction {CHECK}\n{CHECK} = 1\nEnd Function\n")
    from com.sun.star.script.provider import ScriptFrameworkErrorException
    try:
        script = doc.getScriptProvider().getScript(f"vnd.sun.star.script:Standard.M.{CHECK}?language=Basic&location=document")
        return script.invoke((), (), ())[0] == 1
    except ScriptFrameworkErrorException:        # the added function is not there: the code before it has swallowed it
        return False


def check(doc, modules: dict) -> dict:
    lib = doc.BasicLibraries.createLibrary("Standard")
    if not _compiles(doc, lib, ""):              # then the check itself does not work and says nothing about the code
        raise RuntimeError("the check does not work")
    bad = {}
    for name, code in modules.items():
        if not _compiles(doc, lib, code):
            head = code[:m.start()] if (m := PROCEDURE.search(code)) else code
            open_ = unfinished(code)
            names = {n for n, _ in open_}
            bad[name] = open_ + [[m[2], ""] for m in PROCEDURE.finditer(code)
                                 if m[2] not in names and not _compiles(doc, lib, head + m[0])] or [["?", ""]]
    return bad


def _start(root: str, pipe: str):
    """(the running office, a function that ends it with everything it has started)"""
    args = [f"-env:UserInstallation={pathlib.Path(root, 'profile').as_uri()}", "--headless", "--norestore", "--nologo", "--nodefault",
            f"--accept=pipe,name={pipe};urp;"]
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        office = subprocess.Popen([os.path.join(os.environ["UNO_PATH"], "soffice.exe"), *args], **quiet)

        def end():                                 # by its full path: Windows would look into the current folder first
            folder = ctypes.create_unicode_buffer(260)
            ctypes.windll.kernel32.GetSystemDirectoryW(folder, 260)
            subprocess.run([os.path.join(folder.value, "taskkill.exe"), "/T", "/F", "/PID", str(office.pid)], creationflags=subprocess.CREATE_NO_WINDOW, **quiet)
    else:
        office = subprocess.Popen([shutil.which("soffice") or "/usr/lib/libreoffice/program/soffice", *args], start_new_session=True, **quiet)

        def end():
            try:
                os.killpg(office.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    return office, end


def main():
    if sys.platform == "win32":
        sys.path.insert(0, os.environ["UNO_PATH"])       # set by python.exe of LibreOffice; -I leaves it out
    import uno
    from com.sun.star.beans import PropertyValue

    def pv(name, value):
        p = PropertyValue()
        p.Name, p.Value = name, value
        return p
    modules = json.load(sys.stdin)
    root, pipe = tempfile.mkdtemp(prefix="calc-mcp-check-"), f"calc_mcp_check_{os.getpid()}"
    office, end = _start(root, pipe)

    def clean():
        end()
        office.wait()
        shutil.rmtree(root, ignore_errors=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        local = uno.getComponentContext()
        resolver = local.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", local)
        limit = time.monotonic() + 20
        while True:
            try:
                ctx = resolver.resolve(f"uno:pipe,name={pipe};urp;StarOffice.ComponentContext")
                break
            except Exception:
                if time.monotonic() > limit:
                    raise
                time.sleep(0.1)
        desktop = ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
        doc = desktop.loadComponentFromURL("private:factory/scalc", "_blank", 0, (pv("Hidden", True), pv("MacroExecutionMode", 4)))
        answer = json.dumps(check(doc, modules))
    finally:
        clean()
    sys.stdout.write(answer)
    sys.stdout.flush()
    os._exit(0)                  # the ended connection would hold the interpreter


if __name__ == "__main__":
    main()
