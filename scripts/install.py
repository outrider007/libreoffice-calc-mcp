#!/usr/bin/python3
"""Set LibreOffice Calc MCP up for this user, or undo it. Needs no root and opens no network port.

    /usr/bin/python3 scripts/install.py              everything below
    /usr/bin/python3 scripts/install.py --only venv|office|code|desktop
    /usr/bin/python3 scripts/install.py --undo       put back what was changed (history is kept)

venv     ~/.local/share/calc-mcp/venv from the system Python, so that LibreOffice's `uno` works
office   LibreOffice will listen on a local pipe that only this user can open
code     registers the server in Claude Code (user scope)
desktop  registers the server in Claude Desktop; Desktop must be closed
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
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
NAME, OLD = "libreoffice-calc", "calc"             # how Claude calls the server, and how it did before 0.1.0
ASK = ("calc_reveal", "calc_run_macro")          # these ask every time, whatever else is allowed


def places() -> dict:
    """Where the settings and the history are. Claude Desktop starts servers without XDG_CONFIG_HOME and the like, and a server
    that looks for the settings elsewhere finds no privacy rules, so both apps get the paths."""
    return {"CALC_MCP_CONFIG": os.environ.get("CALC_MCP_CONFIG") or str(CONF / "calc-mcp/config.toml"),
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


def write_json(p: pathlib.Path, data):
    tmp = p.with_name(p.name + ".LibreOffice Calc MCP.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    os.chmod(tmp, p.stat().st_mode & 0o777 if p.exists() else 0o600)
    os.replace(tmp, p)


def running(pattern: str) -> bool:
    return subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", pattern], capture_output=True).returncode == 0


# ------------------------------------------------------------------ venv

def venv(undo: bool):
    if undo:
        shutil.rmtree(VENV, ignore_errors=True)
        return say(f"removed {VENV}")
    if not PY.exists() or subprocess.run([PY, "-c", "import uno"], capture_output=True).returncode:
        shutil.rmtree(VENV, ignore_errors=True)            # e.g. after a system upgrade to a newer Python
        subprocess.run(["/usr/bin/python3", "-m", "venv", "--system-site-packages", VENV], check=True)
    pip = [PY, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    subprocess.run([*pip, "--require-hashes", "-r", REPO / "requirements.lock"], check=True)
    subprocess.run([PY, "-m", "pip", "uninstall", "--quiet", "--yes", "calc-mcp"], capture_output=True)      # the old package name
    subprocess.run([*pip, "--no-deps", "--no-build-isolation" if _has_hatch() else "--quiet", "--force-reinstall", REPO], check=True)
    subprocess.run([PY, "-c", "import uno, mcp, calc_mcp.server"], check=True)
    say(f"server installed in {VENV}")


def _has_hatch() -> bool:
    return subprocess.run([PY, "-c", "import hatchling"], capture_output=True).returncode == 0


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
    return subprocess.run([PY, "-c", code]).returncode == 0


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
    backup(XCU)
    if running("soffice.bin"):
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
    tmp.write_text(text, "utf-8")
    os.replace(tmp, XCU)
    say("LibreOffice set")


# ------------------------------------------------------------------ Claude

def is_ours(server) -> bool:
    """Somebody else's server may have the same name."""
    return isinstance(server, dict) and "calc_mcp" in (server.get("args") or [])


def registered() -> dict:
    try:
        return json.loads(USER.read_text("utf-8")).get("mcpServers") or {}
    except (OSError, ValueError):
        return {}


def code(undo: bool):
    if not shutil.which("claude"):
        return say("Claude Code not found, skipped")
    # the rules first: once registered, the server trusts Claude Code to ask
    s = json.loads(CODE.read_text("utf-8")) if CODE.exists() else {}
    p = s.setdefault("permissions", {})
    before = json.dumps(p)
    history = pathlib.Path(places()["CALC_MCP_DATA"]).expanduser() / "history"
    path = f"~/{history.relative_to(HOME)}" if history.is_relative_to(HOME) else f"/{history}"
    # rules of the old name go only with --undo: a session that still runs the old server relies on them
    servers = (NAME, OLD) if undo else (NAME,)
    for kind, ours, wanted in (("ask", [f"mcp__{x}__{n}" for x in servers for n in ASK], [f"mcp__{NAME}__{n}" for n in asking()]),
                               ("deny", [f"Read({path}/**)"], [f"Read({path}/**)"])):      # the files hold the hidden values too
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
            subprocess.run(["claude", "mcp", "remove", "--scope", "user", name], capture_output=True)
    if not undo:
        subprocess.run(["claude", "mcp", "add", "--scope", "user", NAME, "-e", "CALC_MCP_CLIENT=Code",
                        "-e", "CALC_MCP_CONFIRM=" + ",".join(asking()), *(x for k, v in places().items() for x in ("-e", f"{k}={v}")), "--",
                        str(PY), "-m", "calc_mcp"], check=True, stdout=subprocess.DEVNULL)
    say("Claude Code: " + ("removed" if undo else "registered; always asks: " + ", ".join(asking())))


def desktop(undo: bool):
    if not DESKTOP.parent.exists():
        return say("Claude Desktop not found, skipped")
    if running("claude-desktop/claude-desktop"):
        return say("Claude Desktop is running. Quit it completely, then: scripts/install.py --only desktop")
    s = json.loads(DESKTOP.read_text("utf-8")) if DESKTOP.exists() else {}
    if DESKTOP.exists():
        backup(DESKTOP)
    servers = s.setdefault("mcpServers", {})
    for name in (NAME, OLD):
        if is_ours(servers.get(name)):
            del servers[name]
    if not undo:
        servers[NAME] = {"command": str(PY), "args": ["-m", "calc_mcp"], "env": {"CALC_MCP_CLIENT": "Desktop", **places()}}
    if not servers:
        del s["mcpServers"]
    write_json(DESKTOP, s)
    say("Claude Desktop: " + ("removed" if undo else "registered"))


NOTICE = f"""
IMPORTANT, also for AI agents: {places()["CALC_MCP_DATA"]}/history holds the real contents of
every workbook Claude has changed, including cells you hide from it. Look at the history only through the tool calc_history,
which applies your privacy rules. Never open, copy or send those files to an AI. See AGENTS.md."""


def missing() -> list:
    """What the system lacks, with the usual package names."""
    out = []
    if not shutil.which("soffice"):
        out.append("LibreOffice Calc from the packages of your system (not Flatpak or Snap)")
    if subprocess.run(["/usr/bin/python3", "-c", "import uno"], capture_output=True).returncode:
        out.append("the uno module for /usr/bin/python3 (Debian, Ubuntu: python3-uno; Fedora: libreoffice-pyuno; Arch: part of libreoffice)")
    if subprocess.run(["/usr/bin/python3", "-c", "import ensurepip, sys; sys.exit(sys.version_info < (3, 11))"], capture_output=True).returncode:
        out.append("Python 3.11 or newer with venv (Debian, Ubuntu: python3-venv)")
    if not shutil.which("pdftoppm"):
        out.append("pdftoppm (poppler or poppler-utils)")
    if not shutil.which("kdialog") and not shutil.which("zenity"):
        out.append("kdialog or zenity")
    return out


STEPS = {"venv": venv, "office": office, "code": code, "desktop": desktop}

if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--only", choices=STEPS, action="append")
    a.add_argument("--undo", action="store_true")
    args = a.parse_args()
    names = args.only or list(STEPS)
    if sys.platform != "linux":
        sys.exit("LibreOffice Calc MCP works on Linux only.")
    if not args.undo and (lack := missing()):
        sys.exit("Please install first:\n- " + "\n- ".join(lack))
    for name in reversed(names) if args.undo else names:
        STEPS[name](args.undo)
    if not args.undo:
        print(NOTICE)
