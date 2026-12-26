"""Files anywhere on the disk: what is asked, what is remembered, and folders that need the password."""
import os
import pathlib
import stat
import sys

import pytest

from calc_mcp import config as cfg
from calc_mcp import confirm, places, sheets
from test_objects import png

SAVE = dict(action="save_copy")


@pytest.fixture
def free(tmp_path, config):
    f = tmp_path / "moje"
    f.mkdir()
    config(f'slozky = ["{f}"]\n')
    (cfg.path().parent / "allowed-folders.txt").unlink(missing_ok=True)
    yield f
    (cfg.path().parent / "allowed-folders.txt").unlink(missing_ok=True)


@pytest.fixture
def window(monkeypatch):
    """Answers the questions; .say is what the user does, .seen what they were asked."""
    class Window:
        say, seen = "", []
    w = Window()
    w.seen = []
    monkeypatch.setattr(confirm, "ask_folder", lambda q, scope: w.seen.append((q, scope)) or w.say)
    monkeypatch.setattr(confirm, "ask", lambda q, r: w.seen.append((q, None)) or bool(w.say))
    return w


@pytest.fixture
def system(tmp_path, monkeypatch):
    """A folder this account cannot write to, and a stand-in for pkexec that can."""
    if sys.platform == "win32":
        pytest.skip("no pkexec there; such a folder is refused")
    d = tmp_path / "system"
    d.mkdir()
    d.chmod(0o555)
    log, fake = tmp_path / "pkexec.log", tmp_path / "pkexec"

    def put(body='chmod u+w "$dir"; "$@"; r=$?; chmod u-w "$dir"; exit $r'):
        fake.write_text(f'#!/bin/sh\necho "$@" >>"{log}"\nenv >"{log}.env"\nshift\ndir="{d}"\n{body}\n')
        fake.chmod(0o755)
    put()
    monkeypatch.setattr(places, "PKEXEC", str(fake))
    put.log = log
    yield d, put
    d.chmod(0o755)


def test_asks_only_outside(doc, tools, free, window, tmp_path):
    tools.ok("calc_file", **SAVE, path="a.ods")
    tools.ok("calc_file", **SAVE, path=str(free / "pod" / "b.ods"))
    assert not window.seen
    out = tmp_path / "jinde" / "c.ods"
    assert "nepovolil" in tools.fail("calc_file", **SAVE, path=str(out)) and not out.parent.exists()
    window.say = "once"
    assert tools.ok("calc_file", **SAVE, path=str(out))["saved"] == str(out) and out.exists()
    tools.ok("calc_file", action="export", path=str(out.with_name("d.pdf")))
    assert len(window.seen) == 3 and str(out) in window.seen[0][0] and "podsložkách" in window.seen[0][1]
    assert not (cfg.path().parent / "allowed-folders.txt").exists()


def test_always_is_for_the_folder(doc, tools, free, window, tmp_path):
    a = tmp_path / "a"
    window.say = "always"
    assert tools.ok("calc_file", **SAVE, path=str(a / "1.ods"))["always_allowed"] == str(a)
    window.say = ""
    tools.ok("calc_file", **SAVE, path=str(a / "2.ods"))
    tools.ok("calc_file", **SAVE, path=str(a / "pod" / "3.ods"))
    assert len(window.seen) == 1
    tools.fail("calc_file", **SAVE, path=str(tmp_path / "ab" / "4.ods"))              # not a subfolder, only a similar name
    tools.fail("calc_file", **SAVE, path=str(a / ".." / "5.ods"))
    (a / "ven").symlink_to(tmp_path)
    tools.fail("calc_file", **SAVE, path=str(a / "ven" / "6.ods"))
    assert len(window.seen) == 4
    f = cfg.path().parent / "allowed-folders.txt"
    assert f.read_text().startswith("#") and f.read_text().endswith(f"\n{a}\n")
    f.write_text("# nic\n")                                                          # taken back by hand
    tools.fail("calc_file", **SAVE, path=str(a / "7.ods"))
    f.write_text("/x")                                                               # no line break at the end
    assert places.remember(a) and f.read_text() == f"/x\n{a}\n"
    assert not places.remember(pathlib.Path("/x\n/"))


def test_one_click_does_not_open_everything(free, monkeypatch, tmp_path):
    for name in ("HOME", "USERPROFILE"):                                             # Linux, Windows
        monkeypatch.setenv(name, str(tmp_path / "home" / "jana"))
    (tmp_path / "home" / "jana").mkdir(parents=True)
    home, disk = pathlib.Path.home(), pathlib.Path(tmp_path.anchor)                  # / or C:\
    assert home.name == "jana"
    for d in (home, home.parent, disk, disk / "mnt"):
        assert places.alone(d) and places.remember(d)
    assert places.known(home / "x.ods") and places.known(disk / "mnt" / "x.ods") and places.known(disk / "x.ods")
    for p in (home / "Stažené" / "x.ods", disk / "mnt" / "disk" / "x.ods", disk / "etc" / "x.ods"):
        assert not places.known(p), p
    assert not places.alone(home / "Stažené") and not places.alone(disk / "mnt" / "disk")


def test_no_question_when_it_cannot_be_saved_anyway(doc, tools, free, window, tmp_path):
    (tmp_path / "je.ods").write_text("moje")
    window.say = "always"
    assert "nepřepisuji" in tools.fail("calc_file", **SAVE, path=str(tmp_path / "je.ods"))
    assert "druh souboru" in tools.fail("calc_file", **SAVE, path=str(tmp_path / "x.sh"))
    assert "historií" in tools.fail("calc_file", **SAVE, path=str(cfg.path().parent / "x.ods"))
    assert "neexistuje" in tools.fail("calc_file", action="open", path=str(tmp_path / "neni.ods"))
    assert "neexistuje" in tools.fail("calc_file", **SAVE, path="Q:/neni/x.ods" if os.name == "nt" else "/proc/neni/x.ods")
    assert not window.seen and (tmp_path / "je.ods").read_text() == "moje"


def test_private_workbook_is_refused_before_the_question(doc, tools, free, window, config, tmp_path):
    doc.Sheets.getByIndex(0).getCellRangeByName("A1").Value = 5
    config('[[privacy]]\nworkbook = "Bez názvu*"\nhidden = ["List1!A1"]\n')
    window.say = "always"
    assert "skryté" in tools.fail("calc_file", **SAVE, path=str(tmp_path / "x.ods"))
    assert "skryté" in tools.fail("calc_file", action="export", path=str(tmp_path / "x.csv")) and not window.seen


def test_path_that_changes_after_the_answer(doc, tools, free, monkeypatch, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    def swap(q, scope):
        (tmp_path / "a").rmdir()
        (tmp_path / "a").symlink_to(tmp_path / "b")
        return "once"
    monkeypatch.setattr(confirm, "ask_folder", swap)
    assert "vede jinam" in tools.fail("calc_file", **SAVE, path=str(tmp_path / "a" / "x.ods"))
    assert not list((tmp_path / "b").iterdir())


def test_window_shows_strange_names_as_they_are():
    assert places.shown("/a/\u202esdo.x\n/b.ods") == "/a/\ufffdsdo.x\ufffd/b.ods"


def test_open_and_picture_ask_too(doc, tools, free, window, tmp_path, link):
    tools.ok("calc_file", **SAVE, path="z.ods")
    out = tmp_path / "z.ods"
    (free / "z.ods").rename(out)
    png(tmp_path / "o.png", 40, 20)
    picture = dict(action="create", kind="image", options={"path": str(tmp_path / "o.png"), "at": "B2"})
    assert "nepovolil" in tools.fail("calc_file", action="open", path=str(out))
    assert "nepovolil" in tools.fail("calc_object", **picture)
    assert "otevřít" in window.seen[0][0] and "obrázek" in window.seen[1][0]
    window.say = "once"
    assert tools.ok("calc_object", **picture)["image"]
    try:
        assert tools.ok("calc_file", action="open", path=str(out))["opened"] == "z.ods"
        assert "already_open" in tools.ok("calc_file", action="open", path=str(out)) and len(window.seen) == 4
        tools.ok("calc_write", range="A1", values=[["nové"]], workbook="z.ods")
        window.say = ""
        assert tools.ok("calc_destructive", action="save", workbook="z.ods")["saved"] == str(out)      # it is open: no question
    finally:
        for x in sheets.open_docs(link):
            if x.URL.endswith("z.ods"):
                x.CurrentController.Frame.ContainerWindow.setVisible(False)


def test_answers_are_in_the_history(doc, tools, free, window, tmp_path):
    tools.ok("calc_write", range="A1", values=[[1]])
    window.say = "once"
    tools.ok("calc_file", **SAVE, path=str(tmp_path / "h.ods"))
    e = tools.ok("calc_history", author="user")["changes"][0]
    assert e["answer"] == "allowed" and e["what"] == f"dotaz: použít soubor {tmp_path / 'h.ods'}"


# ---------------------------------------------------------------- the administrator's folders

def test_password_folder(doc, tools, free, window, system):
    d, put = system
    doc.Sheets.getByIndex(0).getCellRangeByName("A1").String = "žluť"
    assert "nepovolil" in tools.fail("calc_file", **SAVE, path=str(d / "x.ods")) and not put.log.exists()
    window.say = "once"
    r = tools.ok("calc_file", action="save_as", path=str(d / "x.ods"))
    assert "kopie" in r["note"] and not doc.URL
    f = d / "x.ods"
    assert f.read_bytes()[:2] == b"PK" and f.stat().st_uid == os.getuid() and stat.S_IMODE(f.stat().st_mode) == 0o644
    assert tools.ok("calc_file", action="export", path=str(d / "x.csv"))["exported"] == str(d / "x.csv")
    assert "žluť" in (d / "x.csv").read_text("utf-8")
    assert [("heslo" in q, scope) for q, scope in window.seen] == [(True, None)] * 3
    ran = put.log.read_text().splitlines()
    assert len(ran) == 2 and all(x.startswith("--disable-internal-agent /usr/bin/cp --update=none-fail") for x in ran)
    assert "SHELL=" not in pathlib.Path(f"{put.log}.env").read_text()
    assert "nepřepisuji" in tools.fail("calc_file", **SAVE, path=str(f)) and len(window.seen) == 3
    assert not (cfg.path().parent / "allowed-folders.txt").exists()


def test_password_is_asked_even_in_a_free_folder(doc, tools, free, window, system, config):
    d, put = system
    config(f'slozky = ["{d}"]\n')
    tools.fail("calc_file", **SAVE, path=str(d / "x.ods"))
    assert len(window.seen) == 1 and not put.log.exists()


def test_password_problems(doc, tools, free, window, system, monkeypatch):
    d, put = system
    window.say = "once"
    for body, wanted in (("exit 126", "zavřel"), ("echo Not authorized >&2; echo This incident has been reported. >&2; exit 127", "okno na heslo zavřel, heslo bylo špatné, nebo se okno neotevřelo. Nezkoušej to znovu sám, zeptej se ho. (Not authorized)"), ("echo squash >&2; exit 1", "squash")):
        put(body)
        assert wanted in tools.fail("calc_file", **SAVE, path=str(d / "x.ods"))
    monkeypatch.setattr(places, "SECONDS", 1)
    put("exec sleep 20")
    assert "do 1 s" in tools.fail("calc_file", **SAVE, path=str(d / "x.ods"))
    monkeypatch.setattr(places, "PKEXEC", "/neni")
    seen = len(window.seen)
    assert "pkexec" in tools.fail("calc_file", **SAVE, path=str(d / "x.ods")) and len(window.seen) == seen
    assert not list(d.iterdir())


def test_password_never_replaces_a_file(system, tmp_path):
    """The file appears while the user types the password."""
    from calc_mcp.errors import CalcError
    d, put = system
    d.chmod(0o755)
    (tmp_path / "new.ods").write_text("nové")
    (d / "x.ods").write_text("staré")
    (d / "y.ods").symlink_to(tmp_path / "cíl")
    for name in ("x.ods", "y.ods"):
        with pytest.raises(CalcError):
            places.as_administrator(tmp_path / "new.ods", d / name)
    assert (d / "x.ods").read_text() == "staré" and not (tmp_path / "cíl").exists()


def test_disk_that_cannot_change_the_owner(system, tmp_path):
    d, put = system
    (tmp_path / "new.ods").write_text("nové")
    put('chmod u+w "$dir"; "$@"; chmod u-w "$dir"; exit 1')                # cp made the file, but could not give it away
    assert places.as_administrator(tmp_path / "new.ods", d / "x.ods") and (d / "x.ods").read_text() == "nové"


def test_open_where_the_office_cannot_lock(doc, tools, free, window, system, link):
    """The office would stop at a question about the lock file, and with it every tool."""
    d, put = system
    window.say = "once"
    tools.ok("calc_file", **SAVE, path=str(d / "zamek.ods"))
    try:
        r = tools.ok("calc_file", action="open", path=str(d / "zamek.ods"))
        assert r["opened"] == "zamek.ods" and r["read_only"] is True
    finally:
        for x in sheets.open_docs(link):
            if x.URL.endswith("zamek.ods"):
                x.CurrentController.Frame.ContainerWindow.setVisible(False)
