import json
import os
import signal
import subprocess
import sys
import time

import pytest

from calc_mcp import config, sheets
from calc_mcp.history import journal, track, versions
from sandbox import child_env, end_tree


def cell(doc, a, sheet=0):
    return doc.Sheets.getByIndex(sheet).getCellRangeByName(a)


@pytest.fixture(autouse=True)
def fresh():
    """The wiped test workbook is still the same open document, so forget its history link."""
    d = config.data_dir()
    if d.exists():
        d.rename(d.with_name(f"data-{time.time_ns()}"))
    track._session.clear(), track._signature.clear(), track._full.clear(), track._rest.clear()


def only_journal() -> journal.Journal:
    dirs = [p for p in journal.root().iterdir() if p.is_dir()]
    assert len(dirs) == 1
    return journal.Journal(dirs[0].name)


def test_fifty_changes_from_both(doc, tools, link):
    for i in range(25):
        tools.ok("calc_write", range=f"A{i + 1}", values=[[i, f"=A{i + 1}*2"]])
        cell(doc, f"D{i + 1}").String = f"text {i}"
        track.tick(link)
    r = tools.ok("calc_history", limit=200)["changes"]
    assert [x["author"] for x in r] == ["user", "claude"] * 25
    assert r[0]["cells_before_after"] == {"List1!D25": [None, "text 24"]}
    assert r[1]["cells_before_after"] == {"List1!A25": [None, 24], "List1!B25": [None, "=A25*2"]}
    one = tools.ok("calc_history", range="D7")["changes"]
    assert len(one) == 1 and one[0]["cells_before_after"]["List1!D7"] == [None, "text 6"]
    assert tools.ok("calc_history", action="verify")["ok"] is True


def test_user_typing_during_a_write_is_told_apart(doc, tools, link, user):
    tools.ok("calc_write", range="A1", values=[[1]])
    cell(doc, "C3").Value = 7                                # between two writes, no tick
    tools.ok("calc_write", range="A2", values=[[2]])
    r = tools.ok("calc_history")["changes"]
    assert [(x["author"], list(x["cells_before_after"])) for x in r] == [
        ("claude", ["List1!A2"]), ("user", ["List1!C3"]), ("claude", ["List1!A1"])]


def test_ctrl_z_is_recorded(doc, tools, link):
    tools.ok("calc_write", range="A1", values=[["x"]], label="pokus")
    doc.UndoManager.undo()
    r = tools.ok("calc_history")["changes"][0]
    assert r["author"] == "user" and r["undone"] == "Claude: pokus" and r["cells_before_after"] == {"List1!A1": ["x", None]}


def test_restore_from_change_and_from_version(doc, tools):
    cell(doc, "A1:B2").setFormulaArray((("1", "=A1+1"), ("text", "4")))
    tools.ok("calc_write", range="A1", values=[["nic", "nic"], ["nic", "nic"]])
    change = tools.ok("calc_history")["changes"][0]
    tools.ok("calc_restore", change_id=change["id"], range="B1")
    assert cell(doc, "A1:B2").getFormulaArray() == (("nic", "=A1+1"), ("nic", "nic"))
    r = tools.ok("calc_restore", version=change["version_before"], range="A1:B2")
    assert cell(doc, "A1:B2").getFormulaArray() == (("1", "=A1+1"), ("text", "4")) and r["after"] == [[1, 2], ["text", 4]]
    tools.ok("calc_undo")                                    # restoring is an ordinary step too
    assert cell(doc, "A1").String == "nic"
    assert len(tools.ok("calc_history")["changes"]) == 4     # nothing disappeared


def test_text_stays_text_when_restored(doc, tools):
    cell(doc, "A1").String = "001"
    cell(doc, "A2").String = "=1+1"
    tools.ok("calc_write", range="A1", values=[[5], [6]])
    tools.ok("calc_restore", change_id=tools.ok("calc_history")["changes"][0]["id"])
    assert (cell(doc, "A1").String, cell(doc, "A2").String) == ("001", "=1+1")
    assert cell(doc, "A1").Type.value == cell(doc, "A2").Type.value == "TEXT"


def test_changed_line_is_noticed(doc, tools):
    for i in range(3):
        tools.ok("calc_write", range="A1", values=[[i]])
    f = only_journal().files()[0]
    text = f.read_bytes().decode()
    f.write_bytes(text.replace('"after":[[1.0]]', '"after":[[9.0]]').encode())
    r = tools.ok("calc_history", action="verify")
    assert not r["ok"] and len(r["altered_at"]) == 1
    f.write_bytes("".join(line for i, line in enumerate(text.splitlines(True)) if i != 2).encode())
    assert not tools.ok("calc_history", action="verify")["ok"]
    assert "warning" in tools.ok("calc_history")


def test_no_history_no_change(doc, tools):
    if sys.platform != "win32" and os.getuid() == 0:
        pytest.skip("root may write anywhere")
    tools.ok("calc_write", range="A1", values=[[1]])
    d = only_journal().dir
    f = only_journal().files()[0]
    f.chmod(0o400)
    try:
        assert "historie" in tools.fail("calc_write", range="A1", values=[[2]])
        assert cell(doc, "A1").Value == 1
    finally:
        f.chmod(0o600)
    assert sys.platform == "win32" or d.stat().st_mode & 0o777 == 0o700


def test_killed_in_the_middle(doc, tools, link):
    """The intent stays, the next start records what really got into the workbook, and work goes on."""
    code = """
import sys, os, time
from calc_mcp import lock, privacy, sheets, write
from calc_mcp.bridge import Link
link = Link(os.environ["CALC_MCP_PIPE"]); doc = sheets.pick(link, None); real = write._put; n = 0
def slow(*a):
    global n; real(*a); n += 1
    if n == 130: print("now", flush=True); time.sleep(30)
write._put = slow
with lock.writer():
    write.write(link, doc, sheets.Area(0, 0, 0, 0, 0), [[f"r{i}"] for i in range(260)], privacy.shield_for(doc, link))
"""
    p = subprocess.Popen([sys.executable, "-c", code], env=child_env(), stdout=subprocess.PIPE)
    assert p.stdout.readline().strip() == b"now"
    end_tree(p)
    p.wait()
    assert doc.hasControllersLocked()
    track.tick(link)                                # any other running server cleans up within seconds
    assert not doc.hasControllersLocked()
    doc.UndoManager.undo()                          # the user's Ctrl+Z works and takes back the half
    assert cell(doc, "A1").String == ""
    doc.UndoManager.redo()
    r = tools.ok("calc_history")["changes"]
    assert any(x.get("unfinished") for x in r)
    assert any(x["author"] == "user" and x["cells_total"] == 130 for x in r if "cells_total" in x)
    tools.ok("calc_write", range="C1", values=[["dál"]])
    assert tools.ok("calc_history", action="verify")["ok"]


def test_half_a_line_after_power_loss(doc, tools):
    tools.ok("calc_write", range="A1", values=[[1]])
    with open(only_journal().files()[0], "ab") as f:
        f.write(b'{"id":"dead","time":"2026-')
    tools.ok("calc_write", range="A1", values=[[2]])
    assert tools.ok("calc_history", action="verify")["ok"]
    assert len(tools.ok("calc_history")["changes"]) == 2


def test_same_contents_stored_once(doc, tools, link):
    tools.ok("calc_write", range="A1", values=[[1]])
    j = only_journal()
    a = versions.save(link, doc, j)
    time.sleep(1.1)
    assert versions.save(link, doc, j) == a
    assert (versions.folder(j) / a).stat().st_mode & 0o222 == 0


def test_save_reopen_and_offline_changes(doc, tools, link, tmp_path):
    """An unnamed workbook keeps its history when saved; changes made without us are found later."""
    from calc_mcp.bridge import pv
    d = link.desktop.loadComponentFromURL("private:factory/scalc", "_blank", 0, ())
    try:
        tools.ok("calc_write", range="A1", values=[[1]], workbook=d.Title)
        path = tmp_path / "můj sešit.ods"
        d.storeAsURL(path.as_uri(), ())
        track.tick(link)
        name = path.name
        cell(d, "B1").String = "bez Clauda"
        d.store()
        track._session.clear()
        r = tools.ok("calc_history", workbook=name)["changes"]
        assert [x["author"] for x in r] == ["user", "claude"] and r[0]["cells_before_after"] == {"List1!B1": [None, "bez Clauda"]}
        # Save as makes a branch: both know the past, each has its own future
        other = tmp_path / "kopie.ods"
        d.storeAsURL(other.as_uri(), (pv("FilterName", "calc8"),))
        tools.ok("calc_write", range="A2", values=[["v kopii"]], workbook="kopie.ods")
        r = tools.ok("calc_history", workbook="kopie.ods")["changes"]
        assert len(r) == 3 and r[0]["cells_before_after"] == {"List1!A2": [None, "v kopii"]}
    finally:
        d.setModified(False)
        d.CurrentController.Frame.ContainerWindow.setVisible(False)


def test_open_old_version(doc, tools, link):
    tools.ok("calc_write", range="A1", values=[["stará"]])
    tools.ok("calc_write", range="A1", values=[["nová"]])
    v = tools.ok("calc_history", action="versions")["versions"][0]
    r = tools.ok("calc_restore", version=v, open_copy=True)
    new = [d for d in sheets.open_docs(link) if d.RuntimeUID != doc.RuntimeUID]
    assert len(new) == 1 and r["version"] == v and not new[0].URL
    new[0].CurrentController.Frame.ContainerWindow.setVisible(False)


def test_undo_only_own_steps(doc, tools):
    c = doc.CurrentController
    tools.ok("calc_write", range="A1", values=[[1]], label="první")
    c.select(cell(doc, "C40"))
    c.setFirstVisibleRow(30)
    assert tools.ok("calc_undo")["undone"] == ["Claude: první"]
    assert cell(doc, "A1").String == "" and (c.FirstVisibleRow, sheets.selection(doc)) == (30, [sheets.Area(0, 2, 39, 2, 39)])
    cell(doc, "B1").Value = 5
    assert "uživatele" in tools.fail("calc_undo")
    assert cell(doc, "B1").Value == 5


def test_history_respects_privacy(doc, tools, config):
    cell(doc, "A1:B2").setDataArray((("Trh", "Zisk"), ("BTC", 48731.0)))
    tools.ok("calc_write", range="C2", values=[[1]])
    cell(doc, "B2").Value = 77123
    tools.ok("calc_history")
    config('[[soukromi]]\nsesit="*"\nskryte=["List1[Zisk]"]\n')
    cell(doc, "B2").Value = 55123
    cell(doc, "D2").Value = 3
    # the user moves the private column; old entries must not show it under its old address
    cell(doc, "B1:B2").setDataArray((("x",), (0.0,)))
    cell(doc, "F1:F2").setDataArray((("Zisk",), (55123.0,)))
    for args in ({}, {"range": "B2"}, {"range": "List1"}, {"author": "user"}):
        text = tools("calc_history", **args).content[0].text
        assert not any(x in text for x in ("48731", "77123", "55123")), text
        for e in json.loads(text)["changes"]:
            full = tools("calc_history", change_id=e["id"]).content[0].text
            assert not any(x in full for x in ("48731", "77123", "55123")), full


def test_big_workbook_does_not_slow_things(doc, tools, link):
    n = 20000
    cell(doc, f"A1:J{n}").setDataArray(tuple(tuple(float(i * j) for j in range(10)) for i in range(n)))
    tools.ok("calc_write", range="L1", values=[[0]])
    t = time.time()
    tools.ok("calc_write", range="L1", values=[[1]])
    write = time.time() - t
    t = time.time()
    track.tick(link)
    first, t = time.time() - t, time.time()
    track.tick(link)
    idle = time.time() - t
    print(f"200 000 cells: write {write:.2f} s, compare {first:.2f} s, idle tick {idle * 1000:.0f} ms")
    assert write < 5 and idle < 0.1


def test_asked_to_quit_during_a_write(doc, box):
    """Claude Desktop closing in the middle: the write is finished, no open step is left."""
    import anyio
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters, stdio_client
    data = [[f"=ROW()+{i}"] for i in range(1500)]

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "calc_mcp"], env=child_env())
        with anyio.move_on_after(12):
            async with Client(stdio_client(params)) as c:
                await c.call_tool("calc_status", {})
                async with anyio.create_task_group() as tg:
                    tg.start_soon(c.call_tool, "calc_write", {"range": "A1", "values": data})
                    while cell(doc, "A5").Formula == "":
                        await anyio.sleep(0.02)
                    if sys.platform != "win32":               # there are no signals there: the client only closes stdin and leaves
                        out = subprocess.run(["pgrep", "-f", "-P", str(os.getpid()), "calc_mcp"], capture_output=True, text=True).stdout.split()
                        os.kill(int(out[0]), signal.SIGTERM)
                        await anyio.sleep(3)
                    tg.cancel_scope.cancel()
    try:
        anyio.run(go)
    except BaseException as e:
        print("client ended:", type(e).__name__)
    assert cell(doc, "A1500").Formula == "=ROW()+1499"
    assert not doc.hasControllersLocked()
    doc.UndoManager.undo()
    assert cell(doc, "A1").Formula == ""


# ---------------------------------------------------------------- second review

def test_cut_version_is_not_a_backup(doc, tools, link, monkeypatch):
    tools.ok("calc_write", range="A1", values=[[1]])
    j = only_journal()
    a = versions.save(link, doc, j)
    p = versions.folder(j) / a
    data = p.read_bytes()
    p.chmod(0o600)
    p.write_bytes(data[:20])                                  # left by a full disk or an older server
    b = versions.save(link, doc, j)
    assert b != a and versions.fingerprint(versions.load(j, b)) == a[16:32]
    cell(doc, "A1").Value = 2
    before = versions.names(j)

    def full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(versions.os, "fsync", full)
    with pytest.raises(Exception, match="histori"):
        versions.save(link, doc, j)
    monkeypatch.undo()
    assert versions.names(j) == before
    assert not list((config.data_dir() / "state").glob("version-*"))


def fail_after(monkeypatch, owner, name, good: int):
    from calc_mcp.errors import CalcError
    real, n = getattr(owner, name), []

    def go(*a, **k):
        n.append(1)
        if len(n) > good:
            raise CalcError("history_unwritable", path="x", why="disk")
        return real(*a, **k)
    monkeypatch.setattr(owner, name, go)


def test_history_that_fails_afterwards_takes_the_change_back(doc, tools, monkeypatch):
    cell(doc, "A1:A3").setDataArray((("a",), ("b",), ("c",)))
    tools.ok("calc_write", range="B1", values=[[1]])
    fail_after(monkeypatch, versions, "save", 1)
    assert "nic nezměnil" in tools.fail("calc_structure", action="delete_rows", range="1:2")
    monkeypatch.undo()
    assert cell(doc, "A1:A3").getDataArray() == (("a",), ("b",), ("c",))
    r = tools.ok("calc_history")["changes"]
    assert [x["author"] for x in r] == ["claude"]                  # nothing is blamed on the user
    fail_after(monkeypatch, journal.Journal, "append", 1)
    assert "nic nezměnil" in tools.fail("calc_write", range="A1", values=[["x"]])
    monkeypatch.undo()
    assert cell(doc, "A1").String == "a"


def test_history_that_fails_after_an_undo_says_so(doc, tools, monkeypatch):
    tools.ok("calc_write", range="A1", values=[["x"]])
    fail_after(monkeypatch, journal.Journal, "append", 1)
    text = tools.fail("calc_undo")
    assert cell(doc, "A1").String == "" and "PROBĚHLA" in text and "nic nezměnil" not in text


def test_version_by_time_finds_a_state_that_came_back(doc, tools, link):
    from calc_mcp.history import show
    tools.ok("calc_write", range="A1", values=[["A"]])
    j, names = only_journal(), []
    for text in ("A", "B", "A"):
        cell(doc, "A1").String = text
        names.append(versions.save(link, doc, j))
        j.append(author="user", tool="save", version=names[-1], rules="")
        time.sleep(1.1)
        last = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 1))
        assert show.find_version(j, last)[1] == names[-1], text
    assert names[0] == names[2] != names[1]


def test_one_save_is_one_line(doc, tools, link, tmp_path):
    d = link.desktop.loadComponentFromURL("private:factory/scalc", "_blank", 0, ())
    config.path().write_text(f'folders = ["{tmp_path.as_posix()}"]\n', "utf-8")
    servers = [({}, {}, {}) for _ in range(2)]

    def ticks():
        for mine in servers:                                  # every running server watches on its own
            for now, saved in zip((track._signature, track._full, track._rest), mine):
                now.clear(), now.update(saved)
            track._rest.clear()
            track.tick(link)
            for now, saved in zip((track._signature, track._full, track._rest), mine):
                saved.clear(), saved.update(now)
    try:
        tools.ok("calc_write", range="A1", values=[[1]], workbook=d.Title)
        ticks()
        tools.ok("calc_file", action="save_as", path="jednou.ods", workbook=d.Title)
        ticks()

        def saves():
            return [x["author"] for x in tools.ok("calc_history", workbook="jednou.ods", limit=50)["changes"] if x["what"] == "save"]
        assert saves() == ["claude"]
        for value in (2, 3, 2):                               # the same contents saved again is a new save
            cell(d, "A1").Value = value
            ticks()
            link.main(d.store)
            ticks(), ticks()
        assert saves() == ["user"] * 3 + ["claude"]
        cell(d, "A1").Value = 4
        ticks()
        tools.ok("calc_destructive", action="save", workbook="jednou.ods")
        ticks()
        assert saves() == ["claude"] + ["user"] * 3 + ["claude"]
    finally:
        config.path().unlink(missing_ok=True)
        d.setModified(False)
        d.CurrentController.Frame.ContainerWindow.setVisible(False)


def test_restore_of_separate_arrays_with_the_same_text(doc, tools):
    cell(doc, "A1:B9").setDataArray(tuple((float(i), 2.0) for i in range(1, 10)))
    for a in ("C1", "C9"):
        cell(doc, a).setArrayFormula("=SUM($A$1:$A$9*$B$1:$B$9)")
    cell(doc, "D1:D3").setArrayFormula("=A1:A3")
    cell(doc, "C2:C8").setDataArray(tuple((float(i),) for i in range(7)))
    tools.ok("calc_write", range="E1", values=[[1]])
    v = tools.ok("calc_history")["changes"][0]["version_before"]
    want = cell(doc, "C1:D9").getFormulaArray()
    for a in ("C1", "C9", "D1:D3"):
        cell(doc, a).clearContents(1 | 2 | 4 | 16)
    cell(doc, "C3").Value = 99
    tools.ok("calc_restore", range="C1:D9", version=v)
    assert cell(doc, "C1:D9").getFormulaArray() == want
    assert cell(doc, "D3").Value == 3


def test_expected_holds_until_the_write_begins(doc, tools, monkeypatch):
    cell(doc, "B2").Value = 100
    real = versions.save

    def slow(*a):
        out = real(*a)
        cell(doc, "B2").Value = 250                          # the user, while the version is being stored
        return out
    monkeypatch.setattr(versions, "save", slow)
    text = tools.fail("calc_write", range="B2", values=[[1]], expected=[[100]])
    monkeypatch.undo()
    assert "250" in text and cell(doc, "B2").Value == 250
    monkeypatch.setattr(versions, "save", slow)
    track._session.clear()
    r = tools.ok("calc_write", range="B2", values=[[2]])
    monkeypatch.undo()
    assert r["before"] == [[250]]
    assert tools.ok("calc_history", range="B2")["changes"][0]["cells_before_after"] == {"List1!B2": [250, 2]}


def test_typing_is_not_swallowed_by_a_long_write(doc, tools, user):
    import threading
    user.start_typing(doc, "H5", "1234")
    out = []
    t = threading.Thread(target=lambda: out.append(tools("calc_write", range="A1", values=[[f"=ROW()+{i}"] for i in range(1500)])))
    t.start()
    while cell(doc, "A3").Formula == "":
        time.sleep(0.01)
    user.type("\n")
    t.join(30)
    time.sleep(0.5)
    titles = doc.UndoManager.getAllUndoActionTitles()
    assert cell(doc, "H5").String == "1234" and len(titles) == 2 and not out[0].is_error, titles
