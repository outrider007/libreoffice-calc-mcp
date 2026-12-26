import os
import pathlib
import shutil
import sys
import tempfile
import time

import pytest
import uno

# One sandbox per test process; the user's settings and history are never touched.
ROOT = pathlib.Path(tempfile.mkdtemp(prefix="calcmcp-"))
PIPE = f"calc_test_{os.getpid()}"
os.environ.update(CALC_MCP_CONFIG=str(ROOT / "config.toml"), CALC_MCP_DATA=str(ROOT / "data"), CALC_MCP_PIPE=PIPE)
(ROOT / "rt").mkdir(mode=0o700)
os.environ["XDG_RUNTIME_DIR"] = os.environ["CALC_MCP_RUN"] = str(ROOT / "rt")

from calc_mcp import sheets  # noqa: E402
from calc_mcp.bridge import Office  # noqa: E402
from keys import Keys  # noqa: E402
from sandbox import Sandbox  # noqa: E402

if sys.platform == "win32":
    from calc_mcp import system
    sys.executable = system.python()[0]          # in the Python of LibreOffice it is a folder


def pytest_addoption(parser):
    parser.addoption("--keyboard", choices=("only", "none"), help="only the tests that type, or only the others")


def pytest_collection_modifyitems(config, items):
    if want := config.getoption("--keyboard"):
        items[:] = [i for i in items if ("user" in i.fixturenames) == (want == "only")]


@pytest.fixture(scope="session")
def box():
    s = Sandbox(PIPE, str(ROOT / "box")).start()
    s.first = s.wait()           # kept: connections of one process share objects, a dying one breaks the others
    time.sleep(1)
    yield s
    s.stop()
    shutil.rmtree(ROOT, ignore_errors=True)


@pytest.fixture(scope="session")
def office(box):
    return Office(PIPE)


class User:
    """The person at the keyboard."""

    def __init__(self, link, box):
        self.link = link
        self.keys = Keys(str(box.root / "run" / "wl-test"))

    def start_typing(self, doc, cell: str, text: str):
        c = doc.CurrentController
        c.select(c.ActiveSheet.getCellRangeByName(cell))
        c.Frame.ComponentWindow.setFocus()
        if sys.platform == "win32":
            self.come_forward(c)
        time.sleep(0.15)
        self.keys.type(text)
        time.sleep(0.25)

    def come_forward(self, controller):
        """On a shared desktop another window may have the keyboard."""
        window = controller.Frame.ContainerWindow.getWindowHandle(uno.ByteSequence(b"\0" * 16), 1)      # SystemDependent.SYSTEM_WIN32
        self.keys.bring_forward(window)

    def type(self, *parts):
        self.keys.type(*parts)
        time.sleep(0.3)


@pytest.fixture(scope="session")
def link(office):
    """Direct access for checking results. Tests drive the office from this thread."""
    from calc_mcp.bridge import Link
    return Link(PIPE)


@pytest.fixture(scope="session")
def user(link, box):
    return User(link, box)


@pytest.fixture
def doc(link):
    """One visible workbook, wiped before each test.

    It is not closed and reopened: LibreOffice 26.8 with Qt on Wayland crashes now and then when
    windows close (docs/libreoffice-notes.md), without any help from us.
    """
    d = sheets.open_docs(link)[0]
    c = d.CurrentController
    if sheets.is_editing(d):
        Keys(str(ROOT / "box" / "run" / "wl-test")).type("\x1b")
        time.sleep(0.2)
    s = d.Sheets
    s.insertNewByName("blank__", 0)
    for name in [n for n in s.ElementNames if n != "blank__"]:
        s.getByName(name).unprotect("")
        s.removeByName(name)
    s.getByIndex(0).Name = "List1"
    for names in (d.DatabaseRanges, d.NamedRanges):
        for n in names.ElementNames:
            names.removeByName(n)
    c.select(s.getByIndex(0).getCellByPosition(0, 0))
    c.setFirstVisibleRow(0)
    c.setFirstVisibleColumn(0)
    d.UndoManager.clear()
    d.setModified(False)
    c.Frame.ContainerWindow.setFocus()
    (ROOT / "config.toml").unlink(missing_ok=True)
    return d


@pytest.fixture(autouse=True)
def no_real_password(monkeypatch):
    """The window for the password would open on the user's own desktop."""
    from calc_mcp import places
    monkeypatch.setattr(places, "PKEXEC", "/usr/bin/false")


@pytest.fixture
def config():
    def put(text: str):
        if sys.platform == "win32":              # as users have to write paths there
            text = text.replace("\\", "/")
        (ROOT / "config.toml").write_text(text, "utf-8")
    yield put
    (ROOT / "config.toml").unlink(missing_ok=True)


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Tools:
    """Calls the tools through a real MCP client, like Claude does."""

    def __call__(self, name, /, **args):
        import anyio
        from mcp import Client
        from calc_mcp import server

        async def go():
            async with Client(server.mcp) as c:
                return await c.call_tool(name, args)
        return anyio.run(go)

    def ok(self, name, /, **args):
        import json
        r = self(name, **args)
        assert not r.is_error, r.content[0].text
        return json.loads(r.content[0].text)

    def fail(self, name, /, **args) -> str:
        r = self(name, **args)
        assert r.is_error, r.content[0].text
        return r.content[0].text


@pytest.fixture
def tools(doc):
    return Tools()
