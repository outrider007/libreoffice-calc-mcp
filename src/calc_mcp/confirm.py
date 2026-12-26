"""Asking the user directly, in a window of their own desktop.

Claude cannot answer it, and it does not depend on how the Claude app handles permissions.
No answer means no.
"""
from __future__ import annotations

import html
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import time

from . import config, system
from .bridge import pipe_name
from .errors import CalcError
from .i18n import t

SECONDS = 60
SCREEN = ("QT_QPA_PLATFORM", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE",
          "XDG_CURRENT_DESKTOP", "KDE_FULL_SESSION", "KDE_SESSION_VERSION", "XDG_CONFIG_DIRS", "LANG", "LC_ALL")
READING = 0.7
BROKEN = re.compile(r"(cannot|could not|failed to) (open|connect to) display|connection broke|^kdialog:| kdialog:", re.I)


def by_client(tool: str) -> bool:
    """The installer names here the tools for which the client itself is set to ask every time."""
    names = os.environ.get("CALC_MCP_CONFIRM", "")
    return tool in ("calc_reveal" if names == "client" else names).split(",")


def environment() -> dict:
    """Claude Desktop starts the server without the variables that lead to the screen. The LibreOffice we work in
    has them, and its screen is the one the user is looking at."""
    env = dict(os.environ)
    try:
        office = system.office_environment(pipe_name(config.load()))
    except (CalcError, OSError):
        return env
    if office.get("WAYLAND_DISPLAY") or office.get("DISPLAY"):
        for name in SCREEN:
            env.pop(name, None)
        env.update({k: v for k, v in office.items() if k in SCREEN})
    return env


def ask(question: str, reason: str | None) -> bool:
    """True only when the user has clicked Allow, False when they said no. When they could not or did not answer,
    CalcError says why; that means no as well."""
    text = question
    if reason:
        text += "\n\n" + t("reveal_reason", reason="".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in " ".join(reason.split()))[:200])
    return bool(_windows(text, t("allow")) if system.WINDOWS else _window(text, t("allow")))


def ask_folder(question: str, scope: str) -> str:
    """"once", "always" or "" for no. With zenity there is no "always". `scope` says what the tick means."""
    if system.WINDOWS:
        return _windows(question + "\n\n" + scope, t("allow_short"), t("again"))
    if not shutil.which("kdialog"):
        return _window(question, t("allow"))
    with tempfile.TemporaryDirectory(prefix="calc-mcp-") as d:
        return _window(question + "\n\n" + scope, t("allow_short"), pathlib.Path(d) / "answer")


def _windows(text: str, allow: str, again: str | None = None) -> str:
    try:
        said = system.ask({"title": "LibreOffice Calc MCP", "text": text, "deny": t("deny"), "allow": allow, "tick": again, "reading": READING}, SECONDS)
    except (OSError, subprocess.SubprocessError) as e:
        raise CalcError("confirm_window", why=str(e)) from None
    if said == "timeout":
        raise CalcError("confirm_timeout", seconds=SECONDS)
    return "" if said == "no" else said


def _window(text: str, allow: str, again: pathlib.Path | None = None) -> str:
    """`again`: the window gets the box "Do not ask again" and kdialog notes there that it was ticked."""
    if shutil.which("kdialog"):
        # The window takes the keyboard, maybe in the middle of a word. Enter and the space bar press the first
        # button, so that one refuses: 0 = the first button, 1 = the second one, 2 = Esc or the window closed.
        cmd = ["kdialog", "--title", "LibreOffice Calc MCP", "--yes-label", t("deny"), "--no-label", allow,
               *(("--dontagain", f"{again}:folder") if again else ()), "--warningyesno", html.escape(text).replace("\n", "<br>")]
        allowed, denied = 1, (0, 2)
    elif shutil.which("zenity"):
        cmd = ["zenity", "--question", "--no-markup", "--title", "LibreOffice Calc MCP", "--ok-label", allow,
               "--cancel-label", t("deny"), "--default-cancel", "--text", text]
        allowed, denied = 0, (1,)
    else:
        raise CalcError("confirm_window", why=t("confirm_missing"))
    env = environment()
    if not (env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")):        # kdialog would only crash
        raise CalcError("confirm_window", why=t("confirm_screen"))
    # kdialog puts a tick on the first button and a red sign on the second one, the opposite of what they mean here
    env["XDG_CONFIG_DIRS"] = f"{pathlib.Path(__file__).with_name('dialog')}:{env.get('XDG_CONFIG_DIRS') or '/etc/xdg'}"
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, env=env | {"QT_FORCE_STDERR_LOGGING": "1"}, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=SECONDS)
    except subprocess.TimeoutExpired:
        raise CalcError("confirm_timeout", seconds=SECONDS) from None
    except OSError as e:
        raise CalcError("confirm_window", why=str(e)) from None
    said = " ".join(p.stderr.decode(errors="replace").split())
    # kdialog ends with 1 also when it does not understand its arguments, at once and with a message of its own.
    # An answer sooner than anyone can read the question does not count either.
    if not BROKEN.search(said):
        if p.returncode in denied:
            return ""
        if p.returncode == allowed and time.monotonic() - start >= READING:
            return "always" if again and again.exists() and "folder=false" in again.read_text("utf-8", "replace").split() else "once"
    raise CalcError("confirm_window", why=said[-300:] or f"{cmd[0]}: {p.returncode}")
