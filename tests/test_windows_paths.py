"""Paths on Windows: one file has many names there, and a mere look at \\\\server\\x sends a hash of the user's password to it.
Needs no LibreOffice window."""
import os
import pathlib
import subprocess
import sys
import time

import pytest

from calc_mcp import config, formulas, places, privacy, system
from calc_mcp.errors import CalcError

windows = pytest.mark.skipif(sys.platform != "win32", reason="paths of Windows")
ODS = {".ods"}
SERVER = r"\\192.0.2.1\data"                       # an address nobody has: a touch would take many seconds


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The user's folder with Documents, settings and history; the root is the long name of the place."""
    root = pathlib.Path(os.path.realpath(tmp_path))
    for d in ("Documents", "jinde", ".calc-mcp/history"):
        (root / d).mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.setenv("CALC_MCP_CONFIG", str(root / ".calc-mcp" / "config.toml"))
    monkeypatch.setenv("CALC_MCP_DATA", str(root / ".calc-mcp"))
    monkeypatch.setattr(system, "documents", lambda: root / "Documents")
    return root


@pytest.fixture
def no_network(monkeypatch):
    """Fails when anything on another computer is asked for."""
    def guard(where, name):
        real = getattr(where, name)

        def f(p, *a, **k):
            s = os.fspath(p) if isinstance(p, (str, os.PathLike)) else ""
            assert not s.replace("/", "\\").upper().startswith(("\\\\1", "\\\\?\\UNC", "\\\\S")), f"{name}({s})"
            return real(p, *a, **k)
        monkeypatch.setattr(where, name, f)
    for name in ("stat", "lstat", "readlink", "open", "listdir", "scandir"):
        guard(os, name)
    guard(os.path, "realpath")
    start = time.monotonic()
    yield
    assert time.monotonic() - start < 3


def settings(home, text):
    (home / ".calc-mcp" / "config.toml").write_text(text, "utf-8")


def rule(workbook):
    return f"[[privacy]]\nworkbook = '{workbook}'\nhidden = ['A']\n"


def key(fn, *a, **k):
    with pytest.raises(CalcError) as e:
        fn(*a, **k)
    return e.value.key


def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def short(p):
    import win32api
    s = win32api.GetShortPathName(str(p))
    if s.lower() == str(p).lower():
        pytest.skip("this disk makes no short names")
    return s


class Doc:
    """What private_file needs to know about the workbook the formula is in."""

    def __init__(self, p=None):
        self.URL = p.as_uri() if p else ""


def addresses(p):
    """The same file in every form that the office may understand."""
    s, u = str(p), p.as_posix()
    drive, rest = u[0], u[2:]
    return [s, u, s.upper(), s.lower(), f"/{u}", f"file:///{u}", f"FILE:///{u.upper()}", f"file://localhost/{u}", f"file:/{u}", f"file:{u}",
            f"file://{u}", f"file:///{drive}|{rest}", f"{drive}|{rest}", f"file:///{s}", p.as_uri(),
            f"file:///{u.replace('/', '%5C')}", f"file:///{u}?x", f"file:///{u}#x", f"\\\\?\\{s}", f"//?/{u}", f"file:////?/{u}", f"\\\\.\\{s}",
            f"{s}::$DATA", f"{s}.", f"{s} ", f"{p.parent}\\x\\..\\{p.name}", f"file:///{p.parent.as_posix()}/./{p.name}", f" {s}"]


# ---------------------------------------------------------------- privacy

@windows
def test_private_file_in_every_form(home):
    d = home / "tajné věci"
    d.mkdir()
    p, free = d / "Deník 2026.ods", home / "jinde" / "volný.ods"
    p.touch()
    free.touch()
    s = str(d)
    for r in (rf"{s}\*", f"{d.as_posix()}/*", s.replace("\\", "//") + "/*", s.upper() + "/*.ODS", r"~\tajné věci\*", "~/TAJNÉ věci/deník*.ods", f"\\\\?\\{s}\\*",
              str(p), f"file:///{p.as_posix()}", "deník*.ods", "DENÍK 2026.ods", r"*\tajné věci\*", "*/tajné věci/*"):
        settings(home, rule(r))
        for a in addresses(p):
            assert privacy.private_file(a, Doc(free)), (r, a)
        assert privacy.private_file(r"..\tajné věci\Deník 2026.ods", Doc(free)), r
        assert privacy.private_file("../TAJNÉ%20věci/Deník%202026.ods", Doc(free)), r
        assert privacy.private_file("Deník 2026.ods", Doc(p)), r
        for a in (str(free), free.as_uri(), "volný.ods", "https://example.com/Deník 2026.ods"):
            assert not privacy.private_file(a, Doc(free)), (r, a)
        cfg = config.load()
        for n in (str(p), str(p).upper(), p.as_posix(), f"\\\\?\\{p}"):
            assert privacy.protected_name(cfg, p.name, n), (r, n)
        assert not privacy.protected_name(cfg, free.name, str(free)), r


@windows
def test_private_file_through_links_and_short_names(home):
    d = home / "tajné věci s dlouhým jménem"
    d.mkdir()
    p, doc = d / "Deník obchodů 2026.ods", Doc(home / "jinde" / "a.ods")
    p.touch()
    junction(home / "spoj", d)
    (home / "odkaz").symlink_to(d, target_is_directory=True)
    (home / "relativní").symlink_to(d.name, target_is_directory=True)
    (home / "nic.ods").symlink_to(p)
    ways = [home / "spoj" / p.name, home / "odkaz" / p.name, home / "relativní" / p.name, home / "nic.ods"]
    for r in (rf"{d}\*", "deník*.ods", rf"{home}\spoj\*", rf"{home}\odkaz\*.ods"):          # a rule may go through a link as well
        settings(home, rule(r))
        for w in (p, *ways):
            assert privacy.private_file(str(w), doc) and privacy.private_file(w.as_uri(), doc), (r, w)
            assert privacy.protected_name(config.load(), w.name, str(w)), (r, w)
    for r in (rf"{d}\*", "deník*.ods", str(p), short(p), rf"{short(d)}\*"):
        settings(home, rule(r))
        assert privacy.private_file(short(p), doc) and privacy.private_file("file:///" + short(p).replace("\\", "/").lower(), doc), r
        assert privacy.protected_name(config.load(), "x", short(p)) and privacy.protected_name(config.load(), p.name, str(p)), r


@windows
def test_doubt_means_private(home):
    for a in ("smb://192.0.2.1/x.ods", "vnd.sun.star.zip://x/y.ods", "C:x.ods", "CON", "nul.ods", r"\\.\C:\x.ods", r"\\?\GLOBALROOT\x.ods", "a.ods:b", "file:///C%3A/x.ods"):
        assert privacy.private_file(a, Doc(home / "jinde" / "a.ods")), a
    assert privacy.private_file("x.ods")                          # relative to a workbook that has no place yet
    assert not privacy.private_file("x.ods", Doc(home / "jinde" / "a.ods"))


@windows
def test_a_backslash_that_vanished_in_the_settings_is_an_error(home):
    for text in ('workbook = "C:\\new\\beta.ods"', 'workbook = "C:\\temp*"'):                  # \n, \b and \t in double quotes
        settings(home, f"[[privacy]]\n{text}\nhidden = ['A']\n")
        assert key(config.load) == "config_bad"
    settings(home, 'folders = ["C:\\temp"]\n')
    assert key(config.load) == "config_bad"


@windows
def test_open_workbook_through_a_share_of_this_computer(home):
    """A rule with C:\\ holds also for a workbook opened as \\\\localhost\\c$\\..., and the other way round."""
    d = home / "tajné"
    d.mkdir()
    p = d / "deník.ods"
    p.touch()
    share = pathlib.Path(rf"\\localhost\{home.drive[0]}$") / home.relative_to(home.anchor)
    if not share.is_dir():
        pytest.skip("no administrative share")
    other = share / "jinde" / "x.ods"
    for folder in (d, share / "tajné"):
        for r in (rf"{folder}\*", str(folder / "den*.ods"), str(folder / "deník.ods"), rf"{folder.parent}\taj*\*"):
            settings(home, rule(r))
            cfg = config.load()
            for n in (p, share / "tajné" / "deník.ods", str(share).upper() + "\\TAJNÉ\\Deník.ods"):
                assert privacy.protected_name(cfg, "deník.ods", str(n)), (r, n)
            for n in (other, home / "jinde" / "x.ods"):
                assert not privacy.protected_name(cfg, "x.ods", str(n)), (r, n)
    settings(home, rule(rf"{home}\neni\*"))
    assert not privacy.protected_name(config.load(), "x.ods", str(other))


@windows
def test_link_through_a_disk_without_a_letter(home, no_network):
    """L1 leads to \\\\?\\Volume{id}\\...\\L2 and L2 to a server: refused before the server is asked."""
    import win32file
    (home / "L2").symlink_to(SERVER, target_is_directory=True)
    disk = win32file.GetVolumeNameForVolumeMountPoint(home.anchor)
    (home / "Documents" / "L1").symlink_to(disk + str((home / "L2").relative_to(home.anchor)), target_is_directory=True)
    assert key(places.find, r"L1\x.ods", ODS) in ("path_name", "path_network")


# ---------------------------------------------------------------- our own folder

@windows
def test_own_folder_is_out_of_reach(home):
    own, doc = home / ".calc-mcp", Doc(home / "jinde" / "a.ods")
    (own / "history" / "verze s dlouhým jménem").mkdir()
    p = own / "history" / "verze s dlouhým jménem" / "tajná verze.ods"
    p.touch()
    junction(home / "spoj", own)
    (home / "Documents" / "odkaz").symlink_to(own / "history", target_is_directory=True)
    forms = [str(p), p.as_posix(), str(p).upper(), f"\\\\?\\{p}", rf"~\.CALC-MCP\{p.relative_to(own)}", rf"..\.calc-mcp\{p.relative_to(own)}",
             str(home / "spoj" / p.relative_to(own)), rf"odkaz\{p.relative_to(own / 'history')}", str(own / "new.ods")]
    for f in forms:
        assert key(places.find, f, ODS) == "folder_own", f
        if not f.startswith(("~", "odkaz")):
            assert privacy.private_file(f, doc), f
    for a in addresses(p):
        assert privacy.private_file(a, doc), a
    assert key(places.find, short(p), ODS) == "folder_own" and privacy.private_file(short(p), doc)


# ---------------------------------------------------------------- other computers

NETWORK = [rf"{SERVER}\x.ods", "//192.0.2.1/data/x.ods", r"\\?\UNC\192.0.2.1\data\x.ods", "//?/unc/192.0.2.1/data/x.ods", r"/\192.0.2.1\data\x.ods",
           r"\\server\share\x.ods", r"\\server@SSL\DavWWWRoot\x.ods", rf"{SERVER}\povoleno\..\x.ods"]


@windows
def test_network_is_refused_untouched(home, no_network):
    doc = Doc(home / "jinde" / "a.ods")
    for a in NETWORK:
        assert key(places.find, a, ODS) == "path_network", a
        assert key(privacy.private_file, a, doc) == "path_network", a
        assert key(privacy.private_file, "file:" + a.replace("\\", "/"), doc) == "path_network", a
    for a in ("file://192.0.2.1/data/x.ods", "file://///192.0.2.1/data/x.ods", "file:///%5C%5C192.0.2.1/data/x.ods", "file:%2F%2F192.0.2.1/data/x.ods",
              "file://127.0.0.1/C:/x.ods"):
        assert key(privacy.private_file, a, doc) == "path_network", a
        assert key(places.find, a, ODS) in ("path_network", "path_name"), a


@windows
def test_link_to_the_network_is_not_followed(home, no_network):
    (home / "Documents" / "ven").symlink_to(SERVER, target_is_directory=True)
    (home / "Documents" / "ven.ods").symlink_to(rf"{SERVER}\x.ods", target_is_directory=True)     # or Python asks the server
    (home / "Documents" / "dál").symlink_to(home / "Documents" / "ven", target_is_directory=True)
    for f in (r"ven\x.ods", "ven.ods", r"dál\pod\x.ods"):
        assert key(places.find, f, ODS) == "path_network", f
        assert key(privacy.private_file, str(home / "Documents" / f), Doc(home / "a.ods")) == "path_network", f


@windows
def test_network_folder_the_user_allowed(home, monkeypatch):
    """This computer through its own share stands in for a server."""
    share = pathlib.Path(rf"\\localhost\{home.drive[0]}$") / home.relative_to(home.anchor)
    if not share.is_dir():
        pytest.skip("no administrative share")
    (home / "jinde" / "x.ods").touch()
    f = share / "jinde" / "x.ods"
    assert key(places.find, str(f), ODS) == "path_network"
    for allow in (lambda: settings(home, f"folders = ['{share}\\jinde']\n"),
                  lambda: (home / ".calc-mcp" / "allowed-folders.txt").write_text(f"{str(share).upper()}\\jinde\n", "utf-8")):
        allow()
        for a in (str(f), str(f).upper(), f"\\\\?\\UNC\\{str(f)[2:]}", f.as_posix()):
            assert places.known(places.find(a, ODS)), a
            assert not privacy.private_file(a, Doc(home / "a.ods")), a
        assert key(places.find, str(share / "x.ods"), ODS) == "path_network"
        assert key(places.find, str(share / "jinde" / ".." / "x.ods"), ODS) == "path_network"
        settings(home, "")
    settings(home, f"folders = ['{share}']\n")                                                # not even so
    assert key(places.find, str(share / ".calc-mcp" / "history" / "x.ods"), ODS) == "folder_own"
    assert privacy.private_file(str(share / ".calc-mcp" / "history" / "x.ods"), Doc(home / "a.ods"))


@windows
def test_open_workbook_may_be_on_the_network(home, monkeypatch):
    monkeypatch.setattr(os.path, "realpath", lambda p, **k: str(p))
    monkeypatch.setattr(os.path, "samefile", lambda a, b: False)
    monkeypatch.setattr(os, "readlink", lambda p: (_ for _ in ()).throw(OSError()))
    assert places.find(rf"{SERVER}\x.ods", ODS, mine=True) == pathlib.Path(rf"{SERVER}\x.ods")
    assert not privacy.private_file(rf"{SERVER}\x.ods", Doc(home / "a.ods"), mine=True)


# ---------------------------------------------------------------- names

@windows
def test_names_that_are_no_files(home):
    for n in ("a.ods:b", "a.ods::$DATA", "a.ods:b.ods", "CON.ods", "con", "NUL .ods", "Com1.x.ods", "LPT9.ods", "com\u00b9.ods", "CONIN$.ods", "a.ods.",
              "a.ods ", "a .ods/x.ods.", "b /x.ods", "a?.ods", "a*.ods", 'a".ods', "a<b.ods", "a|b.ods", "a\nb.ods", "a\0b.ods"):
        assert key(places.find, n, ODS) == "path_name", n
        assert key(places.find, str(home / "jinde") + "\\" + n, ODS) == "path_name", n
    for n in (r"\\.\C:\x.ods", r"\\.\pipe\x.ods", "//./C:/x.ods", r"\\?\GLOBALROOT\Device\x.ods", r"\\?\Volume{0}\x.ods", r"\??\C:\x.ods", "Q:x.ods"):
        assert key(places.find, n, ODS) == "path_name", n
    for n in ("console.ods", "com10.ods", "a.b.ods", " a.ods", "č [1] #2 100%.ods", "COM.ods", ".ods.ods"):
        assert places.find(n, ODS) == home / "Documents" / n, n


@windows
def test_find_gives_one_name(home):
    p = home / "jinde" / "Tabulka s dlouhým jménem.ods"
    p.touch()
    junction(home / "spoj", p.parent)
    (home / "relativní.ods").symlink_to(r"jinde\Tabulka s dlouhým jménem.ods")
    for a in (str(p).upper(), p.as_posix(), f"\\\\?\\{p}", r"~\jinde\TABULKA s dlouhým jménem.ods", rf"..\jinde\{p.name}", str(home / "spoj" / p.name),
              str(home / "relativní.ods"), str(p)[2:]):
        assert str(places.find(a, ODS)) == str(p), a
    junction(home / "kruh", home / "kruh2")
    junction(home / "kruh2", home / "kruh")
    assert key(places.find, str(home / "kruh" / "x.ods"), ODS)
    assert str(places.find(short(p), ODS)) == str(p)


# ---------------------------------------------------------------- allowed folders

@windows
def test_one_click_does_not_open_everything(home):
    P = pathlib.Path
    for d in (P("C:\\"), P("C:\\Data"), P("C:\\Users"), P("c:\\users"), P("D:\\"), home, home.parent, P(str(home).upper())):
        assert places.alone(d) and places.remember(d), d
    assert places.known(home / "x.ods") and places.known(P("C:\\x.ods")) and places.known(P("C:\\DATA\\x.ods"))
    for p in (home / "jinde" / "x.ods", P("C:\\Data\\pod\\x.ods"), P("C:\\Users\\nekdo\\x.ods"), P("C:\\Windows\\x.ods")):
        assert not places.known(p), p
    assert not places.alone(home / "jinde") and not places.alone(P("C:\\Data\\pod"))


@windows
def test_allowed_folders(home):
    f, a = home / ".calc-mcp" / "allowed-folders.txt", home / "Jiná složka"
    assert not places.known(a / "x.ods")
    assert places.remember(a) and f.read_text("utf-8").endswith(f"\n{a}\n")
    for text in (str(a), str(a).upper(), a.as_posix(), f"\\\\?\\{a}", f"# x\n{a}\n"):
        f.write_text(text, "utf-8")
        assert places.known(a / "x.ods") and places.known(pathlib.Path(str(a / "POD" / "x.ods").lower())), text
        assert not places.known(home / "Jiná složka 2" / "x.ods") and not places.known(home / "x.ods"), text
    for text in ("Jiná složka", rf"C:{a.name}", str(a)[2:], "# " + str(a)):
        f.write_text(text, "utf-8")
        assert not places.known(a / "x.ods"), text
    settings(home, f"folders = ['{str(a).upper()}']\n")
    assert places.known(a / "pod" / "x.ods")


# ---------------------------------------------------------------- formulas and calc_uno

def test_the_place_a_formula_reads_must_be_seen():
    """Runs on Linux too; there nobody calls it."""
    for f in ('=1+1', '=INDIRECT("A"&ROW())', '="DDE("&A1', '=WEBSERVICE("https://example.com/"&A1)', '=SUM(1;_xlfn.WEBSERVICE( "http://x"))',
              "='C:\\x\\a.ods'#$A.A1", "=INDIRECT(\"'C:\\x\\a.ods'#$A.A\"&B1)", '=HYPERLINK("https://example.com")'):
        formulas.check_addresses(f)
    for f in ('=WEBSERVICE(A1)', '=WEBSERVICE("\\\\server\\x")', '=WEBSERVICE("file://server/x")', '=WEBSERVICE("\\"&"\\server\\x")', '=WEBSERVICE("http:"&A1)',
              '=INDIRECT(A1)', '=INDIRECT("\'\\\\ser"&"ver\\x\'#$A.A1")', '=INDIRECT("\'"&B1&"\'#$A.A1")', '=IF(1;INDIRECT(LOWER("\'//S/x\'#A.A1")))',
              "=\\\\server\\x#$A.A1", "=file://server/x#$A.A1", "=[C:\\a.xlsx]A!A1", '=WEBSERVICE(("http://x"))'):
        assert key(formulas.check_addresses, f) == "external_computed", f
    for f in ('=DDE("cmd";"/c calc";"x")', '=RTD("a";"";"b")', '=_xlfn.DDE("soffice";"C:\\a.ods";"A.A1")', '=1+dde("a";"b";"c")'):
        assert key(formulas.check_addresses, f) == "external_dde", f


@windows
def test_network_in_a_text_for_calc_uno():
    for v in (r"\\server\x.png", "//server/x", " \\\\server\\x", r"/\server\x", '=HYPERLINK("\\\\server\\x")', "='//server/x'#$A.A1"):
        assert system.foreign(v), v
    for v in ("", "a // b", r"C:\x", "/", '=HYPERLINK("https://example.com")', "https://example.com", "=A1/B1"):
        assert not system.foreign(v), v
