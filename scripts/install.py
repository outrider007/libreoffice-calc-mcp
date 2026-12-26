#!/usr/bin/python3
"""Set LibreOffice Calc MCP up for this user, or undo it. Needs no root and opens no network port.

    /usr/bin/python3 scripts/install.py              everything below
    /usr/bin/python3 scripts/install.py --only venv|office|code|desktop
    /usr/bin/python3 scripts/install.py --undo       put back what was changed (history is kept)

On Windows run it with the Python of LibreOffice, and everything of ours is in %USERPROFILE%\\.calc-mcp:

    "C:\\Program Files\\LibreOffice\\program\\python.exe" scripts\\install.py

venv     ~/.local/share/calc-mcp/venv from the system Python, so that LibreOffice's `uno` works;
         on Windows .calc-mcp\\packages, nothing goes into Program Files
office   LibreOffice will listen on a local pipe that only this user can open
code     registers the server in Claude Code (user scope)
desktop  registers the server in Claude Desktop; Desktop must be closed
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit("LibreOffice Calc MCP needs Python 3.11 or newer. On Windows it comes with LibreOffice: install a newer LibreOffice and use its python.exe.")

import argparse
import ctypes
import datetime
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import tomllib
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
HOME = pathlib.Path.home()
DATA = pathlib.Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share") / "calc-mcp"
CONF = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
VENV = DATA / "venv"
PY = VENV / "bin/python"
XCU = CONF / "libreoffice/4/user/registrymodifications.xcu"
DESKTOP = CONF / "Claude/claude_desktop_config.json"
CODE = HOME / ".claude/settings.json"
USER = HOME / ".claude.json"                      # only read; Claude Code writes it itself
PIPE = "claude_calc"
URL = f"pipe,name={PIPE};urp;"
LAUNCHER = "calc-mcp-server.py"
OFFICE_RUNS, DESKTOP_RUNS = "soffice.bin", "claude-desktop/claude-desktop"
AGAIN = "scripts/install.py"                      # how to call this script
NAME, OLD = "libreoffice-calc", "calc"             # how Claude calls the server, and how it did before 0.1.0
ASK = ("calc_reveal", "calc_run_macro")          # these ask every time, whatever else is allowed


def _program() -> tuple:
    """The folder with soffice.exe, and whether this Python is the one from there. sys.executable is no help, it is a folder."""
    spec = importlib.util.find_spec("uno")
    if spec and spec.origin and (p := pathlib.Path(spec.origin).parent).joinpath("python.exe").exists():
        return p, True
    found = [pathlib.Path(os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or "C:/Program Files") / "LibreOffice/program"]
    try:
        import winreg
        found.insert(0, pathlib.Path(winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\LibreOffice\UNO\InstallPath")))
    except (ImportError, OSError):
        pass
    return next((p for p in found if (p / "python.exe").exists()), None), False


WINDOWS = sys.platform == "win32"
if WINDOWS:
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"       # or Windows runs a program from the current folder, e.g. Downloads
    DATA = HOME / ".calc-mcp"                     # not in AppData, see config_dir in windows.py
    PACKAGES = DATA / "packages"
    ROAMING = pathlib.Path(os.environ.get("APPDATA") or HOME / "AppData/Roaming")
    LOCAL = pathlib.Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData/Local")
    PROGRAM, RIGHT_PYTHON = _program()
    PY = (PROGRAM or pathlib.Path()) / "python.exe"
    XCU = ROAMING / "LibreOffice/4/user/registrymodifications.xcu"
    DESKTOP = ROAMING / "Claude/claude_desktop_config.json"
    # claude.exe is also the name of Claude Code, only the folder tells them apart
    OFFICE_RUNS, DESKTOP_RUNS = r"\\soffice\.bin$", r"\\(WindowsApps\\Claude_[^\\]+|AnthropicClaude)\\.*\bclaude\.exe$"
    AGAIN = subprocess.list2cmdline([str(PY), str(REPO / "scripts" / "install.py")])
SERVER = [str(PY), str(DATA / LAUNCHER)] if WINDOWS else [str(PY), "-P", "-m", "calc_mcp"]          # -P: no modules from the folder Claude works in


def places() -> dict:
    """Where the settings and the history are. Claude Desktop starts servers without XDG_CONFIG_HOME and the like, and a server
    that looks for the settings elsewhere finds no privacy rules, so both apps get the paths."""
    conf = DATA if WINDOWS else CONF / "calc-mcp"
    return {"CALC_MCP_CONFIG": os.environ.get("CALC_MCP_CONFIG") or str(conf / "config.toml"),
            "CALC_MCP_DATA": os.environ.get("CALC_MCP_DATA") or str(DATA)}


def asking() -> list:
    """Without the ones for which the user has turned the question off in the settings of LibreOffice Calc MCP."""
    try:
        c = tomllib.loads(pathlib.Path(places()["CALC_MCP_CONFIG"]).expanduser().read_text("utf-8"))
    except (OSError, ValueError):
        return list(ASK)
    off = c.get("macros_without_asking", c.get("makra_bez_dotazu")) is True
    return [n for n in ASK if not (off and n == "calc_run_macro")]


def say(text):
    print("•", text)


def backup(p: pathlib.Path) -> pathlib.Path:
    b = p.with_name(f"{p.name}.calc-mcp-{datetime.datetime.now():%Y%m%d-%H%M%S}.bak")
    shutil.copy2(p, b)
    say(f"backup: {b}")
    return b


def read_json(p: pathlib.Path) -> dict:
    return json.loads(p.read_text("utf-8-sig")) if p.exists() else {}        # editors on Windows like to add the mark at the start


def write_json(p: pathlib.Path, data):
    p.parent.mkdir(parents=True, exist_ok=True)            # Claude Code that has not been started yet has no ~/.claude
    tmp = p.with_name(p.name + ".LibreOffice Calc MCP.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8", newline="\n")
    os.chmod(tmp, p.stat().st_mode & 0o777 if p.exists() else 0o600)
    os.replace(tmp, p)


def system_folder() -> str:
    folder = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemDirectoryW(folder, 260)
    return folder.value


def running(pattern: str) -> bool:
    if WINDOWS:                                   # tasklist does not show the folder of a program
        out = subprocess.run([system_folder() + r"\WindowsPowerShell\v1.0\powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Get-Process | ForEach-Object { '' + $_.Path }; exit 0"],
                             stdin=subprocess.DEVNULL, capture_output=True, check=True).stdout.decode(errors="replace")
        return any(re.search(pattern, line, re.I) for line in out.splitlines())
    return subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", pattern], capture_output=True).returncode == 0


# ------------------------------------------------------------------ venv

def venv(undo: bool):
    if WINDOWS:
        return packages(undo)
    if undo:
        shutil.rmtree(VENV, ignore_errors=True)
        return say(f"removed {VENV}")
    if not PY.exists() or subprocess.run([PY, "-P", "-c", "import uno"], capture_output=True).returncode:
        shutil.rmtree(VENV, ignore_errors=True)            # e.g. after a system upgrade to a newer Python
        subprocess.run(["/usr/bin/python3", "-P", "-m", "venv", "--system-site-packages", VENV], check=True)
    pip = [PY, "-P", "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    subprocess.run([*pip, "--require-hashes", "-r", REPO / "requirements.lock"], check=True)
    subprocess.run([PY, "-P", "-m", "pip", "uninstall", "--quiet", "--yes", "calc-mcp"], capture_output=True)      # the old package name
    subprocess.run([*pip, "--no-deps", "--no-build-isolation" if _has_hatch() else "--quiet", "--force-reinstall", REPO], check=True)
    subprocess.run([PY, "-P", "-c", "import uno, mcp, calc_mcp.server"], check=True)
    say(f"server installed in {VENV}")


def _has_hatch() -> bool:
    return subprocess.run([PY, "-P", "-c", "import hatchling"], capture_output=True).returncode == 0


LAUNCH = '''"""Starts LibreOffice Calc MCP. Written by scripts/install.py."""
import pathlib
import site
import sys

here = pathlib.Path(__file__).parent
before = [p for p in sys.path if p != str(here)]
site.addsitedir(str(here / "packages"))          # unlike PYTHONPATH it reads pywin32.pth
sys.path[:] = [p for p in sys.path if p not in (*before, str(here))] + before      # ours first, the user may have other versions

from calc_mcp.__main__ import main

main()
'''


def packages(undo: bool):
    """The venv step on Windows. The new version is prepared beside the old one, so a failed installation changes nothing."""
    new, old = PACKAGES.with_name("packages.new"), PACKAGES.with_name("packages.old")
    if old.exists() and not PACKAGES.exists():             # ended between the two renames below
        _move(old, PACKAGES)
    _free()
    for p in (new, old):
        shutil.rmtree(p, ignore_errors=True)
    if undo:
        if PACKAGES.exists():
            _move(PACKAGES, old)
            shutil.rmtree(old, ignore_errors=True)
        (DATA / LAUNCHER).unlink(missing_ok=True)
        return say(f"removed {PACKAGES}")
    DATA.mkdir(parents=True, exist_ok=True)
    subprocess.run([PY, "-P", "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--only-binary=:all:", "--require-hashes",
                    "--target", new, "-r", REPO / "requirements.lock"], check=True)
    # a plain copy: building a package would download the build tool and start sys.executable, which is a folder here
    shutil.copytree(REPO / "src/calc_mcp", new / "calc_mcp", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run([PY, "-P", "-c", "import site, sys; site.addsitedir(sys.argv[1]); import uno, mcp, calc_mcp.server", new], check=True)
    _free()
    if PACKAGES.exists():
        _move(PACKAGES, old)
    try:
        _move(new, PACKAGES)
    except SystemExit:
        if old.exists():
            _move(old, PACKAGES)
        raise
    (DATA / LAUNCHER).write_text(LAUNCH, "utf-8", newline="\n")
    shutil.rmtree(old, ignore_errors=True)
    say(f"server installed in {PACKAGES}")


BUSY = ("Claude is using the installed version. Quit Claude Desktop completely and end every Claude Code session, then run this again "
        "from a terminal. The installed version was left as it is.")


def _free():
    """Windows refuses to write into a library that a program has loaded."""
    for p in PACKAGES.rglob("*"):
        if p.suffix in (".pyd", ".dll"):
            try:
                open(p, "r+b").close()
            except PermissionError:
                sys.exit(BUSY)


def _move(src: pathlib.Path, dst: pathlib.Path):
    for left in range(50, -1, -1):                         # an antivirus may be reading the new files
        try:
            return os.rename(src, dst)
        except OSError:
            if not left:
                sys.exit(BUSY)
            time.sleep(0.1)


# ------------------------------------------------------------------ LibreOffice

def _set_live(value: str) -> bool:
    """Change the setting inside the running office; nothing has to be closed."""
    code = f"""
import sys, time
from calc_mcp.bridge import Link, pv
for _ in range(25):
    try:
        link = Link({PIPE!r}); break
    except Exception: time.sleep(0.2)
else: sys.exit(3)
p = link.create("com.sun.star.configuration.ConfigurationProvider")
u = p.createInstanceWithArguments("com.sun.star.configuration.ConfigurationUpdateAccess",
                                  (pv("nodepath", "/org.openoffice.Setup/Office"),))
u.setPropertyValue("ooSetupConnectionURL", {value!r}); u.commitChanges()
"""
    return subprocess.run([PY, "-P", "-c", code]).returncode == 0


def office(undo: bool):
    want = "" if undo else URL
    if not XCU.exists():
        return say("LibreOffice has no profile yet: start it once and run this again")
    now = re.search(r'ooSetupConnectionURL" oor:op="fuse"><value>([^<]*)</value>', XCU.read_text("utf-8"))
    current = now[1] if now else ""
    if current and current != URL:
        say(f"LibreOffice already listens on: {current}")
        if "socket" in current:
            say("WARNING: that is a network port. Any program on this computer can control LibreOffice through it.")
        return say("left as it is; clear it yourself if you do not need it, then run this again")
    if current == want:
        return say("LibreOffice is already set")
    if WINDOWS and running(OFFICE_RUNS):
        return say(f"LibreOffice is running. Close it, also its icon next to the clock, then: {AGAIN} --only office" + " --undo" * undo)
    backup(XCU)
    if running(OFFICE_RUNS):
        if not undo:
            subprocess.run(["soffice", f"--accept={URL}"], timeout=20, check=True)
        if not _set_live(want):
            sys.exit("Could not reach the running LibreOffice. Close it and run this again.")
        return say("LibreOffice set, no restart needed" if not undo else "LibreOffice will not listen after its next start; close it to end it now")
    text = XCU.read_text("utf-8")
    text = re.sub(r'<item oor:path="/org.openoffice.Setup/Office"><prop oor:name="ooSetupConnectionURL".*?</item>\n?', "", text)
    if not undo:
        item = ('<item oor:path="/org.openoffice.Setup/Office"><prop oor:name="ooSetupConnectionURL" oor:op="fuse">'
                f"<value>{URL}</value></prop></item>\n")
        text = text.replace("</oor:items>", item + "</oor:items>")
    tmp = XCU.with_name(XCU.name + ".LibreOffice Calc MCP.tmp")
    tmp.write_text(text, "utf-8", newline="\n")
    os.replace(tmp, XCU)
    say("LibreOffice set")


# ------------------------------------------------------------------ Claude

def is_ours(server) -> bool:
    """Somebody else's server may have the same name."""
    args = (server.get("args") or []) if isinstance(server, dict) else []
    return "calc_mcp" in args or any(re.split(r"[\\/]", str(a))[-1] == LAUNCHER for a in args)


def registered() -> dict:
    try:
        return read_json(USER).get("mcpServers") or {}
    except (OSError, ValueError):
        return {}


def claude_code() -> str | None:
    if not WINDOWS:
        return "claude" if shutil.which("claude") else None
    own = HOME / ".local/bin/claude.exe"          # the installer of Claude Code does not always add it to PATH
    path = os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p) and "windowsapps" not in p.lower())     # there it is Desktop
    return str(own) if own.exists() else shutil.which("claude.exe", path=path) or shutil.which("claude.cmd", path=path)


def command(exe: str, *args) -> list | str:
    """claude.cmd from npm runs through cmd.exe, which reads the arguments itself: in quotes only % and " mean something there."""
    if not exe.lower().endswith(".cmd"):
        return [exe, *args]
    line = [exe, *args]
    if any(re.search(r'[%"\r\n]|\\$', a) for a in line):
        sys.exit("Claude Code from npm cannot take a path with % or \" or with \\ at the end. Install Claude Code with its own installer and run this again.")
    return f'"{os.environ.get("COMSPEC") or "cmd.exe"}" /d /v:off /s /c "' + " ".join(f'"{a}"' for a in line) + '"'


def read_rules(history: pathlib.PurePath, home: pathlib.PurePath) -> list:
    """The paths for Read(). On Windows C:\\x is written //c/x; there the absolute form is added, ~/ was not always understood."""
    full = f"/{history.as_posix()}"
    if history.drive.endswith(":"):
        full = f"//{history.drive[0].lower()}{history.as_posix()[2:]}"
    elif history.drive:
        full = history.as_posix()                 # //server/share
    if not history.is_relative_to(home):
        return [f"Read({full}/**)"]
    return [f"Read(~/{history.relative_to(home).as_posix()}/**)"] + ([f"Read({full}/**)"] if history.drive else [])


def code(undo: bool):
    if not (exe := claude_code()):
        return say("Claude Code not found, skipped")
    # the rules first: once registered, the server trusts Claude Code to ask
    s = read_json(CODE)
    p = s.setdefault("permissions", {})
    before = json.dumps(p)
    deny = read_rules(pathlib.Path(places()["CALC_MCP_DATA"]).expanduser() / "history", HOME)
    add = command(exe, "mcp", "add", "--scope", "user", NAME, "-e", "CALC_MCP_CLIENT=Code", "-e", "CALC_MCP_CONFIRM=" + ",".join(asking()),
                  *(x for k, v in places().items() for x in ("-e", f"{k}={v}")), "--", *SERVER)
    # rules of the old name go only with --undo: a session that still runs the old server relies on them
    servers = (NAME, OLD) if undo else (NAME,)
    for kind, ours, wanted in (("ask", [f"mcp__{x}__{n}" for x in servers for n in ASK], [f"mcp__{NAME}__{n}" for n in asking()]),
                               ("deny", deny, deny)):      # the files hold the hidden values too
        new = [r for r in p.get(kind, []) if r not in ours] + ([] if undo else wanted)
        if new:
            p[kind] = new
        else:
            p.pop(kind, None)
    if json.dumps(p) != before:
        if CODE.exists():
            backup(CODE)
        write_json(CODE, s)
    for name in (NAME, OLD):
        if is_ours(registered().get(name)):
            subprocess.run(command(exe, "mcp", "remove", "--scope", "user", name), capture_output=True)
    if not undo:
        subprocess.run(add, check=True, stdout=subprocess.DEVNULL)
    say("Claude Code: " + ("removed" if undo else "registered; always asks: " + ", ".join(asking())))


def desktop_files() -> list:
    """Claude Desktop from an MSIX package keeps its own copy of AppData; it reads the real file only while it has none there."""
    folders = [*sorted(LOCAL.glob("Packages/Claude_*/LocalCache/Roaming/Claude")), DESKTOP.parent] if WINDOWS else [DESKTOP.parent]
    files = [f / DESKTOP.name for f in folders if f.exists()]
    return [f for f in files if f.exists()] or files[:1]


def desktop(undo: bool):
    if not (files := desktop_files()):
        return say("Claude Desktop not found, skipped")
    if running(DESKTOP_RUNS):
        return say(f"Claude Desktop is running. Quit it completely, then: {AGAIN} --only desktop" + " --undo" * (undo and WINDOWS))
    for f in files:
        s = read_json(f)
        if f.exists():
            backup(f)
        servers = s.setdefault("mcpServers", {})
        for name in (NAME, OLD):
            if is_ours(servers.get(name)):
                del servers[name]
        if not undo:
            servers[NAME] = {"command": SERVER[0], "args": SERVER[1:], "env": {"CALC_MCP_CLIENT": "Desktop", **places()}}
        if not servers:
            del s["mcpServers"]
        write_json(f, s)
    say("Claude Desktop: " + ("removed" if undo else "registered"))


NOTICE = f"""
IMPORTANT, also for AI agents: {pathlib.Path(places()["CALC_MCP_DATA"]) / "history"} holds the real contents of
every workbook Claude has changed, including cells you hide from it. Look at the history only through the tool calc_history,
which applies your privacy rules. Never open, copy or send those files to an AI. See AGENTS.md."""
if WINDOWS:
    NOTICE += """

On Windows nothing protects the history from being deleted: any program you run, an AI agent too, can delete it. The lock
(scripts/lock_history.py) exists only for Linux. If the history matters to you, back that folder up."""


def missing() -> list:
    """What the system lacks, with the usual package names."""
    if WINDOWS:
        if not PROGRAM:
            return ["LibreOffice from https://www.libreoffice.org"]
        if not RIGHT_PYTHON:
            sys.exit(f"This is another Python than the one of LibreOffice. Run (in PowerShell with & in front):\n{AGAIN} "
                     + subprocess.list2cmdline(sys.argv[1:]))
        return []
    out = []
    if not shutil.which("soffice"):
        out.append("LibreOffice Calc from the packages of your system (not Flatpak or Snap)")
    if subprocess.run(["/usr/bin/python3", "-I", "-c", "import uno"], capture_output=True).returncode:
        out.append("the uno module for /usr/bin/python3 (Debian, Ubuntu: python3-uno; Fedora: libreoffice-pyuno; Arch: part of libreoffice)")
    if subprocess.run(["/usr/bin/python3", "-I", "-c", "import ensurepip, sys; sys.exit(sys.version_info < (3, 11))"], capture_output=True).returncode:
        out.append("Python 3.11 or newer with venv (Debian, Ubuntu: python3-venv)")
    if not shutil.which("pdftoppm"):
        out.append("pdftoppm (poppler or poppler-utils)")
    if not shutil.which("kdialog") and not shutil.which("zenity"):
        out.append("kdialog or zenity")
    return out


def package() -> str:
    """The MSIX package this runs in, or nothing."""
    size, name = ctypes.c_uint32(256), ctypes.create_unicode_buffer(256)
    return "" if ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(size), name) else name.value


STEPS = {"venv": venv, "office": office, "code": code, "desktop": desktop}

if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--only", choices=STEPS, action="append")
    a.add_argument("--undo", action="store_true")
    args = a.parse_args()
    names = args.only or list(STEPS)
    if sys.platform not in ("linux", "win32"):
        sys.exit("LibreOffice Calc MCP works on Linux and Windows only.")
    if WINDOWS:
        sys.stdout.reconfigure(errors="replace")           # a redirected output may not know the bullet or a letter of a path
        if package().startswith("Claude_"):                # what it writes to AppData, LibreOffice would not see
            sys.exit(f"Run this in a terminal of your own, not inside Claude Desktop:\n{AGAIN}")
    if not args.undo and (lack := missing()):
        sys.exit("Please install first:\n- " + "\n- ".join(lack))
    for name in reversed(names) if args.undo else names:
        STEPS[name](args.undo)
    if not args.undo:
        print(NOTICE)
