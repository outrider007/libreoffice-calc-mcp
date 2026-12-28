"""The connection itself: who may use it, a closed office, a stuck call, the real stdio server."""
import json
import os
import stat
import subprocess
import sys
import threading
import time

import pytest

from calc_mcp import bridge, system
from calc_mcp.bridge import Office
from calc_mcp.errors import CalcError
from sandbox import child_env

WINDOWS = sys.platform == "win32"
TEXT = {"pipe_unsafe": "nepatří tomuto", "timeout": "neodpověděl", "not_listening": "není zapnuté"}


@pytest.mark.skipif(WINDOWS, reason="a pipe is not a file there")
def test_no_network_port_and_private_pipe(link, box):
    p = system.pipe_file(box.pipe)
    st = p.lstat()
    assert st.st_uid == os.getuid() and not stat.S_IMODE(st.st_mode) & 0o022     # connecting needs write permission
    pids = subprocess.run(["pgrep", "-f", f"{box.root}/profile"], capture_output=True, text=True).stdout.split()
    listening = subprocess.run(["ss", "-tulpnH"], capture_output=True, text=True).stdout
    assert pids and not any(f"pid={pid}," in listening for pid in pids)


@pytest.mark.skipif(WINDOWS, reason="a pipe is not a file there")
def test_foreign_pipe_is_refused(monkeypatch, tmp_path):
    import socket
    fake = tmp_path / "s"
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(fake))
    from calc_mcp import linux
    monkeypatch.setattr(linux, "pipe_file", lambda name: fake)
    fake.chmod(0o777)
    with pytest.raises(CalcError, match=TEXT["pipe_unsafe"]):
        bridge.check_pipe("x")
    fake.chmod(0o755)
    bridge.check_pipe("x")
    monkeypatch.setattr(os, "getuid", lambda: 12345)
    with pytest.raises(CalcError, match=TEXT["pipe_unsafe"]):
        bridge.check_pipe("x")


def test_stuck_call_is_cut_and_next_one_works(office, doc):
    started = time.time()
    with pytest.raises(CalcError, match=TEXT["timeout"]):
        office.call(lambda link: threading.Event().wait(8), timeout=1)
    assert time.time() - started < 2
    assert office.call(lambda link: link.desktop.Name is not None)


def test_dialog_does_not_block_the_next_call(office, doc, user, link):
    def dialog(l):
        h = l.create("com.sun.star.frame.DispatchHelper")
        h.executeDispatch(doc.CurrentController.Frame, ".uno:FormatCellDialog", "", 0, ())
        bridge.uno  # keep
        box = l.create("com.sun.star.awt.Toolkit").createMessageBox(
            doc.CurrentController.Frame.ContainerWindow, bridge.uno.Enum("com.sun.star.awt.MessageBoxType", "INFOBOX"), 1, "t", "t")
        return box.execute()
    with pytest.raises(CalcError, match=TEXT["timeout"]):
        office.call(dialog, timeout=2)
    from calc_mcp import sheets
    assert office.call(lambda l: len(sheets.open_docs(l))) == 1
    for _ in range(4):
        user.type("\x1b")


def test_recovers_after_a_dialog_like_in_real_use(doc, user):
    """In a process of its own with a single connection, as the server runs. Other connections in the test
    process would keep the shared objects alive and hide the failure this guards against."""
    code = """
import os, sys, time
from calc_mcp import sheets, write
from calc_mcp.bridge import Office, uno
from calc_mcp.errors import CalcError
o = Office(os.environ["CALC_MCP_PIPE"])
def stuck(l):
    d = sheets.open_docs(l)[0]; w = d.CurrentController.Frame.ContainerWindow
    cell = d.Sheets.getByIndex(0).getCellRangeByName
    with write.undo_step(l, d, "zaseknuté"):
        cell("A1").String = "před"
        w.Toolkit.createMessageBox(w, uno.Enum("com.sun.star.awt.MessageBoxType", "MESSAGEBOX"), 1, "t", "t").execute()
        cell("A2").String = "po"
try: o.call(stuck, 2); print("no timeout")
except CalcError as e: print("timeout" if e.key == "timeout" else e)
for i in range(3):
    print(o.call(lambda l: sheets.open_docs(l)[0].Sheets.getByIndex(0).getCellRangeByName("A1").String, 5))
print("ready", flush=True); sys.stdin.readline(); time.sleep(1)
print(o.call(lambda l: sheets.open_docs(l)[0].UndoManager.getAllUndoActionTitles(), 5), flush=True)
os._exit(0)
"""
    p = subprocess.Popen([sys.executable, "-c", code], env=child_env(), stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
    lines = []
    while (line := p.stdout.readline()) and line != "ready\n":
        lines.append(line.strip())
    assert lines == ["timeout", "před", "před", "před"], p.stderr.read() if p.poll() is not None else lines
    user.type("\x1b")                               # the user closes the dialog
    out, err = p.communicate("go\n", timeout=15)
    assert "zaseknuté" in out, out + err            # the step was closed properly
    cell = doc.Sheets.getByIndex(0).getCellRangeByName
    assert cell("A2").String == ""                  # and the late job wrote nothing more
    doc.UndoManager.undo()
    assert cell("A1").String == ""


def test_office_dies_during_a_change(doc):
    """The write must end with a clear message, not wait forever for an answer that never comes."""
    code = """
import os, sys, time
sys.path[:0] = ["src", "tests"]
from sandbox import Sandbox
from calc_mcp import sheets
from calc_mcp.bridge import Office
from calc_mcp.errors import CalcError
pipe = f"calc_dies_{os.getpid()}"
s = Sandbox(pipe).start(); k = s.wait(); time.sleep(1); o = Office(pipe)
def change(l):
    d = sheets.open_docs(l)[0]
    def go():
        d.Sheets.getByIndex(0).getCellByPosition(0, 0).Value = 1
        s.kill_office()
        time.sleep(0.5)
        d.Sheets.getByIndex(0).getCellByPosition(0, 1).Value = 1
    l.main(go)
t = time.time()
try: o.call(change, 15); print("nothing")
except CalcError as e: print(e.key, time.time() - t < 5, flush=True)
s.stop(); os._exit(0)
"""
    r = subprocess.run([sys.executable, "-c", code], env=child_env(), capture_output=True, encoding="utf-8", timeout=60)
    assert r.stdout.strip() == "office_closed True", r.stdout + r.stderr[-800:]


def test_office_not_running():
    with pytest.raises(CalcError, match=TEXT["not_listening"]):
        Office("nobody_here").call(lambda link: 1)


def test_real_stdio_server(doc, box):
    """stdout carries only the protocol, even when the office is asked to do things."""
    import anyio
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters, stdio_client
    env = child_env()

    async def go():
        async with Client(stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "calc_mcp"], env=env))) as c:
            names = [x.name for x in (await c.list_tools()).tools]
            r = await c.call_tool("calc_write", {"range": "A1", "values": [["ahoj"]]})
            return names, r
    names, r = anyio.run(go)
    assert "calc_status" in names and json.loads(r.content[0].text)["after"] == [["ahoj"]]


def test_every_tool_says_how_it_behaves():
    """All four hints are there, as true or false, and as they reach a client. Only what is safe to repeat says so."""
    import anyio
    from calc_mcp import server
    hints = {x.name: x.model_dump(by_alias=True)["annotations"] for x in anyio.run(server.mcp.list_tools)}
    kinds = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
    assert not [(n, k) for n, a in hints.items() for k in kinds if type(a[k]) is not bool]

    def those(kind):
        return {n for n, a in hints.items() if a[kind]}
    reading = {"calc_status", "calc_read", "calc_find", "calc_goal_seek", "calc_snapshot", "calc_history", "calc_show", "calc_changes"}
    assert those("readOnlyHint") == reading
    assert those("idempotentHint") == reading - {"calc_changes"}          # the second call no longer shows what the first one did
    assert those("destructiveHint") == {"calc_reveal", "calc_restore", "calc_destructive", "calc_macro", "calc_run_macro"}
    assert those("openWorldHint") == {"calc_write", "calc_restore", "calc_run_macro"}         # formulas that read the web, macros


def test_servers_share_the_lock(monkeypatch, tmp_path):
    """The name of the folder must stay: an older server that is still running locks there too."""
    from calc_mcp import lock
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("CALC_MCP_RUN", str(tmp_path / "calc-mcp"))
    (tmp_path / "calc-mcp").mkdir()
    with open(tmp_path / "calc-mcp/write.lock", "a") as other:
        if WINDOWS:
            system.lock(other.fileno(), wait=True)
        else:
            import fcntl
            fcntl.flock(other, fcntl.LOCK_EX)
        assert lock.try_lock("write") is None
        with pytest.raises(CalcError):
            with lock.writer(0.1):
                pass
    held = lock.try_lock("write")
    assert held and lock.try_lock("write") is None
    held.close()
    lock.try_lock("write").close()
    assert [x.name for x in tmp_path.iterdir()] == ["calc-mcp"]


def test_late_work_in_the_main_thread_is_interrupted_and_awaited():
    """Whoever gives up must not go on before the office has really finished."""
    class Later:
        def addCallback(self, call, _):
            threading.Thread(target=call.notify, args=(None,), daemon=True).start()
    for i in range(20):
        link = object.__new__(bridge.Link)
        link.gone, link.later, did = threading.Event(), Later(), []

        def slow():
            time.sleep(0.3)                          # the office waits for the user
            if i % 2:
                did.append("changed")

        def step():
            try:
                bridge.interruptible(slow)
            except bridge.Abandoned:
                for _ in range(200):                 # cleaning up is never cut off
                    pass
                did.append("taken back")
                raise

        def work():
            try:
                link.main(step)
            except bridge.Abandoned:
                did.append("given up")
        job = bridge._Task(work)
        t = threading.Thread(target=job.run)
        t.start()
        time.sleep(0.05 + i * 0.005)
        job.interrupt()
        t.join(5)
        assert did[-2:] == ["taken back", "given up"], (i, did)


@pytest.mark.parametrize("later", [0, 0.6])
def test_change_behind_a_message_is_taken_back(doc, user, later):
    """The user closes the message long after the time limit, or just at that moment."""
    code = """
import os, sys, time
from calc_mcp import privacy, server, sheets, lock
from calc_mcp.bridge import Office, uno
from calc_mcp.errors import CalcError
o = Office(os.environ["CALC_MCP_PIPE"])
def stuck(l):
    d = sheets.open_docs(l)[0]; w = d.CurrentController.Frame.ContainerWindow
    def go():
        d.Sheets.getByIndex(0).getCellRangeByName("A1").String = "zůstalo"
        w.Toolkit.createMessageBox(w, uno.Enum("com.sun.star.awt.MessageBoxType", "MESSAGEBOX"), 1, "t", "t").execute()
    with lock.writer():
        server.change(l, d, privacy.shield_for(d, l), "test", "zaseknuté", go)
try: o.call(stuck, 4); print("no timeout")
except CalcError as e: print(e.key)
f = lock.try_lock("write"); print("lock", "free" if f else "held")
print("ready", flush=True); sys.stdin.readline()
for _ in range(50):
    if f := lock.try_lock("write"): break
    time.sleep(0.1)
print("lock", "free" if f else "held", flush=True)
os._exit(0)
"""
    p = subprocess.Popen([sys.executable, "-c", code], env=child_env(), stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
    lines = []
    while (line := p.stdout.readline()) and line != "ready\n":
        lines.append(line.strip())
    assert lines == ["timeout", "lock held"], (lines, p.stderr.read() if p.poll() is not None else "")
    time.sleep(later)
    user.type("\x1b")
    out, err = p.communicate("go\n", timeout=15)
    assert out.strip() == "lock free", out + err
    assert doc.Sheets.getByIndex(0).getCellRangeByName("A1").String == "", err
    assert not any("zaseknuté" in x for x in doc.UndoManager.getAllUndoActionTitles())
