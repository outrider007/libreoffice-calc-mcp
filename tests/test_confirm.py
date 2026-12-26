"""The real question window, on the sandbox's own screen, asked by a server started the way Claude Desktop starts it."""
import os
import subprocess
import sys
import time

import pytest

from calc_mcp import system
from conftest import PIPE, ROOT
from sandbox import child_env

WINDOWS = sys.platform == "win32"

CODE = """import sys
from calc_mcp import confirm
confirm.SECONDS = float(sys.argv[1])
screen = {k: v for k, v in confirm.environment().items() if "DISPLAY" in k}
if screen not in ({}, {"WAYLAND_DISPLAY": "wl-test"}):
    sys.exit(f"this would open on the user's desktop: {screen}")
try:
    print(confirm.ask("Smí se to?\\n<b>x</b> & y", "zkouška"))
except confirm.CalcError as e:
    print(e.key, "|", e)
"""


@pytest.fixture
def ask(doc):
    def go(*keys, seconds=20, after=1.8, **more):
        if WINDOWS:
            env = child_env(**more)
        else:
            env = {"HOME": os.environ["HOME"], "PATH": "/usr/bin", "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
                   "CALC_MCP_CONFIG": os.environ["CALC_MCP_CONFIG"], "CALC_MCP_PIPE": PIPE} | more
            assert not {"DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"} & set(env)
        p = subprocess.Popen([sys.executable, "-c", CODE, str(seconds)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        if keys:
            time.sleep(after)
            assert p.poll() is None, p.communicate()
            if WINDOWS:
                import win32gui
                keys[0].bring_forward(win32gui.FindWindow(None, "LibreOffice Calc MCP"))
                time.sleep(0.2)
            keys[0].type(*keys[1:])
        out, err = p.communicate(timeout=30)
        return out.strip() or err
    return go


@pytest.mark.skipif(WINDOWS, reason="needed only where a screen has a name")
def test_the_screen_is_the_one_of_the_office(box, doc):
    env = system.office_environment(PIPE)
    assert env["WAYLAND_DISPLAY"] == "wl-test" and env["XDG_RUNTIME_DIR"] == str(ROOT / "box" / "run")


def test_answers(ask, user):
    for keys in ("\x1b",), ("\n",), (" ", "\n"), ("p", "\n"), ("5", "\n"):       # typed into the window by accident
        assert ask(user.keys, *keys) == "False", keys
    assert ask(user.keys, "<right>", "\n") == "True"


FOLDER = CODE.replace('print(confirm.ask("Smí se to?\\n<b>x</b> & y", "zkouška"))', 'print(repr(confirm.ask_folder("Uložit?\\n/a/b & <i>c</i>.ods", "Platí pro /a/b")))')


def test_box_that_allows_the_folder(ask, user, monkeypatch):
    import test_confirm
    assert "ask_folder" in FOLDER
    monkeypatch.setattr(test_confirm, "CODE", FOLDER)
    for keys, wanted in ((("\n",), ""), (("\x1b",), ""), (("<right>", "\n"), "once"), (("<right>", "\t", " ", "\t", "\t", "\n"), "always"),
                         (("\t", "\t", " ", "\n"), "")):                  # ticked, but refused
        assert ask(user.keys, *keys) == repr(wanted), keys


def test_no_answer(ask):
    assert ask(seconds=3).startswith("confirm_timeout")


@pytest.mark.skipif(WINDOWS, reason="kdialog; see test_windows.py")
def test_window_that_cannot_open(ask, tmp_path):
    r = ask(CALC_MCP_PIPE="calc_test_nothing_listens_here")       # no office to ask, and no screen of our own
    assert r.startswith("confirm_window") and "screen" in r
    for code, output, wanted in ((134, "no Qt platform plugin", "platform plugin"), (1, "cannot open display", "open display"), (7, "", "kdialog: 7"),
                                 (1, "kdialog: Neznámá volba", "Neznámá"), (1, "", "kdialog: 1"), (255, "The Wayland connection broke.", "broke")):
        (tmp_path / "kdialog").write_text(f"#!/bin/sh\necho '{output}' >&2\nexit {code}\n")
        (tmp_path / "kdialog").chmod(0o755)
        r = ask(PATH=f"{tmp_path}:/usr/bin")
        assert r.startswith("confirm_window") and wanted in r
