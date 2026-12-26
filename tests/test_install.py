"""The installer on a made-up home folder: what it changes, it puts back."""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import types

import pytest

XCU = '<?xml version="1.0"?>\n<oor:items>\n<item oor:path="/x"><prop oor:name="y"><value>1</value></prop></item>\n</oor:items>\n'


def load():
    spec = importlib.util.spec_from_file_location("install", pathlib.Path(__file__).parent.parent / "scripts/install.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def setup(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("the Linux side")
    m = load()
    m.CONF = tmp_path / "conf"
    for name in ("CALC_MCP_CONFIG", "CALC_MCP_DATA"):         # conftest.py sets them for the server
        monkeypatch.delenv(name, raising=False)
    m.XCU, m.DESKTOP, m.CODE, m.USER = tmp_path / "lo/reg.xcu", tmp_path / "Claude/d.json", tmp_path / "code.json", tmp_path / "user.json"
    for p, text in ((m.XCU, XCU), (m.DESKTOP, '{"other": 1}'), (m.CODE, '{"permissions": {"ask": ["Bash(rm *)"], "allow": ["x"]}}')):
        p.parent.mkdir(exist_ok=True)
        p.write_text(text)
    m.calls = []

    def run(cmd, **how):
        assert cmd[0] == "claude", cmd           # nothing else may really run
        m.calls.append((cmd, json.loads(m.CODE.read_text())["permissions"]["ask"]))
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(m.subprocess, "run", run)
    monkeypatch.setattr(m.shutil, "which", lambda name: "/x/" + name)
    monkeypatch.setattr(m, "running", lambda pattern: False)
    return m


def test_there_and_back(setup):
    m = setup
    before = [json.loads(p.read_text()) for p in (m.DESKTOP, m.CODE)]
    for _ in range(2):                           # twice is the same as once
        for step in (m.office, m.code, m.desktop):
            step(False)
    assert m.XCU.read_text().count(m.URL) == 1 and "socket" not in m.XCU.read_text()
    assert json.loads(m.DESKTOP.read_text())["mcpServers"]["libreoffice-calc"]["args"] == ["-P", "-m", "calc_mcp"]
    asks = json.loads(m.CODE.read_text())["permissions"]["ask"]
    assert asks == ["Bash(rm *)", "mcp__libreoffice-calc__calc_reveal", "mcp__libreoffice-calc__calc_run_macro"]
    cmd, then = next(x for x in m.calls if "add" in x[0])
    assert json.loads(m.CODE.read_text())["permissions"]["deny"] == [f"Read(~/{(m.DATA / 'history').relative_to(m.HOME)}/**)"]
    assert "CALC_MCP_CONFIRM=calc_reveal,calc_run_macro" in cmd and set(asks) == set(then)      # the rule came first
    for step in (m.desktop, m.code, m.office):
        step(True)
    assert m.URL not in m.XCU.read_text() and m.XCU.read_text().endswith("</oor:items>\n")
    assert [json.loads(p.read_text()) for p in (m.DESKTOP, m.CODE)] == before


def test_macros_without_asking(setup):
    m = setup
    (m.CONF / "calc-mcp").mkdir(parents=True)
    for text, wanted in (("makra_bez_dotazu = true", ["calc_reveal"]), ("makra_bez_dotazu = false", ["calc_reveal", "calc_run_macro"])):
        (m.CONF / "calc-mcp/config.toml").write_text(text)
        m.calls.clear()
        m.code(False)
        assert json.loads(m.CODE.read_text())["permissions"]["ask"] == ["Bash(rm *)"] + ["mcp__libreoffice-calc__" + n for n in wanted]
        assert "CALC_MCP_CONFIRM=" + ",".join(wanted) in next(c for c, _ in m.calls if "add" in c)      # else nobody would ask


def test_says_what_is_missing(setup, monkeypatch):
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    assert len(setup.missing()) == 5
    assert "calc_history" in setup.NOTICE


def test_leaves_a_foreign_setting_alone(setup, capsys):
    m = setup
    other = 'ooSetupConnectionURL" oor:op="fuse"><value>socket,host=localhost,port=2002;urp;</value>'
    m.XCU.write_text(XCU.replace("</oor:items>", f'<item><prop oor:name="{other}</prop></item>\n</oor:items>'))
    text = m.XCU.read_text()
    m.office(False)
    assert m.XCU.read_text() == text and "WARNING" in capsys.readouterr().out


def test_running_desktop_is_not_touched(setup, monkeypatch):
    monkeypatch.setattr(setup, "running", lambda pattern: True)
    text = setup.DESKTOP.read_text()
    setup.desktop(False)
    assert setup.DESKTOP.read_text() == text


def test_replaces_the_old_name_and_nobody_elses(setup):
    m = setup
    mine, foreign = {"command": "x", "args": ["-m", "calc_mcp"]}, {"command": "y", "args": ["other"]}
    m.CODE.write_text('{"permissions": {"ask": ["mcp__calc__calc_reveal", "mcp__calc__calc_run_macro", "Bash(rm *)"]}}')
    for old, left in ((mine, ["libreoffice-calc"]), (foreign, ["calc", "libreoffice-calc"])):
        m.calls.clear()
        m.DESKTOP.write_text(json.dumps({"mcpServers": {"calc": old}}))
        m.USER.write_text(json.dumps({"mcpServers": {"calc": old}}))
        m.desktop(False), m.code(False)
        assert sorted(json.loads(m.DESKTOP.read_text())["mcpServers"]) == left
        assert any(c[-1] == "calc" and "remove" in c for c, _ in m.calls) == (old is mine)
    asks = json.loads(m.CODE.read_text())["permissions"]["ask"]
    assert set(asks) == {"Bash(rm *)"} | {f"mcp__{x}__{n}" for x in ("calc", "libreoffice-calc") for n in m.ASK}      # a running session needs the old ones
    m.code(True)
    assert json.loads(m.CODE.read_text())["permissions"]["ask"] == ["Bash(rm *)"]


def test_other_folders_reach_both_apps(setup, monkeypatch, tmp_path):
    """Claude Desktop starts servers without XDG_CONFIG_HOME: without the paths it would find no privacy rules."""
    m = setup
    m.DATA = tmp_path / "data/calc-mcp"
    m.code(False), m.desktop(False)
    want = {"CALC_MCP_CONFIG": str(m.CONF / "calc-mcp/config.toml"), "CALC_MCP_DATA": str(m.DATA)}
    env = json.loads(m.DESKTOP.read_text())["mcpServers"]["libreoffice-calc"]["env"]
    cmd = next(c for c, _ in m.calls if "add" in c)
    assert want.items() <= env.items() and all(f"{k}={v}" in cmd for k, v in want.items())
    monkeypatch.setenv("CALC_MCP_CONFIG", str(tmp_path / "jiné.toml"))
    monkeypatch.setenv("CALC_MCP_DATA", str(tmp_path / "jinde"))
    m.calls.clear()
    m.code(False), m.desktop(False)
    env = json.loads(m.DESKTOP.read_text())["mcpServers"]["libreoffice-calc"]["env"]
    assert (env["CALC_MCP_CONFIG"], env["CALC_MCP_DATA"]) == (str(tmp_path / "jiné.toml"), str(tmp_path / "jinde"))
    assert f"Read(/{tmp_path}/jinde/history/**)" in json.loads(m.CODE.read_text())["permissions"]["deny"]


# ---------------------------------------------------------------- Windows, on Linux with a made-up home, LibreOffice and Claude

HOME = "Žluťoučký kůň & syn"
real_windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


@pytest.fixture
def win(tmp_path, monkeypatch):
    home, program = tmp_path / HOME, tmp_path / "Program Files/LibreOffice/program"
    program.mkdir(parents=True)
    (program / "python.exe").touch()
    for name in ("CALC_MCP_CONFIG", "CALC_MCP_DATA"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (("HOME", home), ("USERPROFILE", home), ("APPDATA", home / "AppData/Roaming"), ("LOCALAPPDATA", home / "AppData/Local")):
        monkeypatch.setenv(name, str(value))
    with monkeypatch.context() as c:
        c.setattr(sys, "platform", "win32")
        c.setattr(importlib.util, "find_spec", lambda name: types.SimpleNamespace(origin=str(program / "uno.py")))
        m = load()
    assert m.WINDOWS and m.RIGHT_PYTHON and m.PY == program / "python.exe" and m.missing() == []
    m.msix = m.LOCAL / "Packages/Claude_abc/LocalCache/Roaming/Claude/claude_desktop_config.json"
    for p, text in ((m.XCU, XCU), (m.msix, '{"mine": "ž"}'), (m.CODE, "{}"), (home / ".local/bin/claude.exe", "")):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, "utf-8")
    m.calls, m.processes, m.pip = [], "", 0

    def run(cmd, **how):
        cmd = [str(x) for x in cmd]
        m.calls.append(cmd)
        if cmd[0] == r"C:\System32\WindowsPowerShell\v1.0\powershell.exe":
            return subprocess.CompletedProcess(cmd, 0, m.processes.encode())
        if cmd[1:5] == ["-P", "-m", "pip", "install"]:
            new = pathlib.Path(cmd[cmd.index("--target") + 1])
            new.mkdir()
            (new / "lib.pyd").write_text(str(len(m.calls)))
            if m.pip:
                raise subprocess.CalledProcessError(m.pip, cmd)
        else:
            assert cmd[0] == str(m.PY) and cmd[1:3] == ["-P", "-c"] or cmd[0].endswith("claude.exe"), cmd
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(m, "system_folder", lambda: r"C:\System32")
    monkeypatch.setattr(m.subprocess, "run", run)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    return m


def test_windows_there_and_back(win):
    m = win
    (m.DATA / "history").mkdir(parents=True)
    (m.DATA / "config.toml").write_text("macros = false")
    for _ in range(2):
        for step in m.STEPS.values():
            step(False)
    assert m.PACKAGES == m.HOME / ".calc-mcp/packages" and (m.PACKAGES / "calc_mcp/__main__.py").exists()
    assert sorted(p.name for p in m.DATA.iterdir()) == ["calc-mcp-server.py", "config.toml", "history", "packages"]
    assert m.XCU.read_text("utf-8").count(m.URL) == 1
    server = json.loads(m.msix.read_text("utf-8"))["mcpServers"]["libreoffice-calc"]
    assert [server["command"], *server["args"]] == [str(m.PY), str(m.DATA / "calc-mcp-server.py")]
    assert server["env"] == {"CALC_MCP_CLIENT": "Desktop", "CALC_MCP_CONFIG": str(m.DATA / "config.toml"), "CALC_MCP_DATA": str(m.DATA)}
    add = next(c for c in m.calls if "add" in c)
    assert add[-3:] == ["--", server["command"], *server["args"]]
    assert "Read(~/.calc-mcp/history/**)" in json.loads(m.CODE.read_text("utf-8"))["permissions"]["deny"]
    assert "nothing protects" in m.NOTICE and str(m.DATA / "history") in m.NOTICE
    for step in reversed(m.STEPS.values()):
        step(True)
    assert m.URL not in m.XCU.read_text("utf-8")
    assert json.loads(m.msix.read_text("utf-8")) == {"mine": "ž"} and not json.loads(m.CODE.read_text("utf-8"))["permissions"]
    assert sorted(p.name for p in m.DATA.iterdir()) == ["config.toml", "history"]


def test_windows_failed_installation_leaves_the_old_one(win, monkeypatch):
    m = win
    m.venv(False)
    lib = m.PACKAGES / "lib.pyd"
    first = lib.read_text()
    m.pip = 1
    with pytest.raises(subprocess.CalledProcessError):
        m.venv(False)
    m.pip = 0
    lib.chmod(0o400)                             # like a library in use: it cannot be opened for writing
    for undo in (False, True):
        with pytest.raises(SystemExit, match="Quit Claude"):
            m.venv(undo)
    lib.chmod(0o600)
    rename = os.rename

    def refuse(src, dst):
        if pathlib.Path(src).name == "packages.new":
            raise PermissionError
        rename(src, dst)
    monkeypatch.setattr(m.os, "rename", refuse)
    with pytest.raises(SystemExit):
        m.venv(False)
    assert lib.read_text() == first and (m.DATA / m.LAUNCHER).exists()
    monkeypatch.setattr(m.os, "rename", rename)
    m.PACKAGES.rename(m.DATA / "packages.old")             # ended between the two renames
    m.pip = 1
    with pytest.raises(subprocess.CalledProcessError):
        m.venv(False)
    assert lib.read_text() == first


def test_windows_running_programs(win, capsys):
    m = win
    for path, office, desktop in ((r"C:\Program Files\LibreOffice\program\soffice.bin", True, False),
                                  (r"C:\Program Files\WindowsApps\Claude_1.2.3.0_x64__pzs8sxrjxfjjc\app\Claude.exe", False, True),
                                  (r"C:\Users\Žofie\AppData\Local\AnthropicClaude\app-1.2.3\claude.exe", False, True),
                                  (r"C:\Users\Žofie\.local\bin\claude.exe", False, False),
                                  (r"C:\Users\Žofie\AppData\Roaming\Claude\claude-code\2.1.0\claude.exe", False, False),
                                  (r"C:\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe", False, False)):
        m.processes = f"\r\nC:\\Windows\\explorer.exe\r\n{path}\r\n"
        assert (m.running(m.OFFICE_RUNS), m.running(m.DESKTOP_RUNS)) == (office, desktop), path
        before = m.XCU.read_text("utf-8"), m.msix.read_text("utf-8")
        if office:
            m.office(False)
            assert "Close it" in capsys.readouterr().out
        if desktop:
            m.desktop(False)
            assert "Quit it" in capsys.readouterr().out
        if office or desktop:
            assert (m.XCU.read_text("utf-8"), m.msix.read_text("utf-8")) == before


def test_windows_which_desktop_settings(win):
    """A new file in the folder of the package would hide the real one with the user's other servers."""
    m = win
    assert m.desktop_files() == [m.msix]
    m.DESKTOP.parent.mkdir(parents=True)
    assert m.desktop_files() == [m.msix]
    m.DESKTOP.write_text("\ufeff{}", "utf-8")
    assert m.desktop_files() == [m.msix, m.DESKTOP]
    m.desktop(False)                             # the mark at the start does not matter
    assert all("libreoffice-calc" in json.loads(p.read_text("utf-8"))["mcpServers"] for p in (m.msix, m.DESKTOP))
    m.msix.unlink()
    assert m.desktop_files() == [m.DESKTOP]
    m.DESKTOP.unlink()
    assert m.desktop_files() == [m.msix]
    shutil.rmtree(m.msix.parent)
    assert m.desktop_files() == [m.DESKTOP]


def test_windows_another_python(win, monkeypatch):
    monkeypatch.setattr(win, "RIGHT_PYTHON", False)
    with pytest.raises(SystemExit) as e:
        win.missing()
    assert f'"{win.PY}" ' in str(e.value) and "install.py" in str(e.value)
    monkeypatch.setattr(win, "PROGRAM", None)
    assert "libreoffice.org" in win.missing()[0]


def test_windows_paths_in_rules_and_commands(win, monkeypatch):
    m, W = win, pathlib.PureWindowsPath
    assert m.read_rules(W(r"C:\Users\Eva N\.calc-mcp\history"), W(r"c:\users\eva n")) == [
        "Read(~/.calc-mcp/history/**)", "Read(//c/Users/Eva N/.calc-mcp/history/**)"]
    assert m.read_rules(W(r"D:\h\history"), W(r"C:\Users\Eva")) == ["Read(//d/h/history/**)"]
    assert m.read_rules(W(r"\\nas\data\history"), W(r"C:\Users\Eva")) == ["Read(//nas/data/history/**)"]
    monkeypatch.setenv("COMSPEC", r"C:\Windows\cmd.exe")
    assert m.command(r"C:\a b\claude.exe", "x y") == [r"C:\a b\claude.exe", "x y"]
    assert m.command(r"C:\a b\claude.CMD", "x&calc", "--") == r'"C:\Windows\cmd.exe" /d /v:off /s /c ""C:\a b\claude.CMD" "x&calc" "--""'
    for bad in ("100%PATH%", 'a" & calc', "C:\\x\\", "a\ncalc"):
        with pytest.raises(SystemExit):
            m.command("claude.cmd", bad)
    assert m.is_ours({"args": [r"C:\Users\Eva N\.calc-mcp\calc-mcp-server.py"]}) and m.is_ours({"args": ["-m", "calc_mcp"]})
    assert not m.is_ours({"args": [r"C:\other\server.py", 3]}) and not m.is_ours({"command": "x"}) and not m.is_ours(None)


def test_windows_launcher(tmp_path):
    """It finds the packages, reads their .pth files and prefers them to a version of the user's."""
    m = load()
    for folder, text in (("packages/calc_mcp", "import extra, sys\ndef main(): print('ours', extra.X, sys.argv[1:])"), ("other/calc_mcp", "raise SystemExit(9)")):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "__init__.py").touch()
        (tmp_path / folder / "__main__.py").write_text(text)
    (tmp_path / "packages/x.pth").write_text("deep\n")
    (tmp_path / "packages/deep").mkdir()
    (tmp_path / "packages/deep/extra.py").write_text("X = 1")
    (tmp_path / m.LAUNCHER).write_text(m.LAUNCH, "utf-8")
    python = str(pathlib.Path(importlib.util.find_spec("uno").origin).with_name("python.exe")) if sys.platform == "win32" else sys.executable
    p = subprocess.run([python, str(tmp_path / m.LAUNCHER), "a b"], env={**os.environ, "PYTHONPATH": str(tmp_path / "other")}, capture_output=True, text=True)
    assert p.stdout.strip() == "ours 1 ['a b']", p.stderr


@real_windows
def test_windows_cmd_gets_the_arguments_whole(tmp_path):
    m = load()
    folder = tmp_path / "Tom & Jerry (x) ^ů"
    folder.mkdir()
    (folder / "show.py").write_text("import json, os, sys; open(os.environ['OUT'], 'w').write(json.dumps(sys.argv[1:]))")
    (folder / "claude.cmd").write_text(f'@echo off\n"{m.PY}" "%~dp0show.py" %*\n')
    args = ["mcp", "add", "-e", f"X={folder}", "--", r"C:\Program Files\x.exe", "a&b", "ž|^<!>", "k"]
    subprocess.run(m.command(str(folder / "claude.cmd"), *args), check=True, env={**os.environ, "OUT": str(tmp_path / "out")})
    assert json.loads((tmp_path / "out").read_text()) == args


@real_windows
def test_windows_sees_processes_and_libraries_in_use(tmp_path, monkeypatch):
    m = load()
    assert m.running(r"\\explorer\.exe$") or m.running(r"\\python\.exe$")
    assert not m.running("no such program") and not m.package().startswith("Claude_")
    import _ctypes
    m.PACKAGES = tmp_path
    lib = shutil.copy(_ctypes.__file__, tmp_path / "x.pyd")
    m._free()
    import ctypes
    loaded = ctypes.WinDLL(str(lib))
    with pytest.raises(SystemExit):
        m._free()
    _ctypes.FreeLibrary(loaded._handle)


def test_settings_of_a_claude_that_was_never_started(setup, tmp_path):
    p = tmp_path / ".claude" / "settings.json"
    setup.write_json(p, {"a": "č"})
    assert setup.read_json(p) == {"a": "č"} and [x.name for x in p.parent.iterdir()] == ["settings.json"]


@real_windows
def test_windows_runs_nothing_from_the_current_folder(tmp_path, monkeypatch):
    """The installer is often started from Downloads, and Windows looks for a program in the current folder first."""
    m = load()
    who = pathlib.Path(m.system_folder()) / "whoami.exe"
    for name in ("claude.exe", "powershell.exe", "claude.cmd"):
        shutil.copy(who, tmp_path / name)
    (tmp_path / "pip.py").write_text("raise SystemExit(77)")
    (tmp_path / "json.py").write_text("raise SystemExit(77)")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", os.environ["PATH"]]))
    monkeypatch.setattr(m, "HOME", tmp_path / "home")
    assert pathlib.Path(m.claude_code() or "C:/none").parent not in (tmp_path, pathlib.Path("."))
    assert m.running(r"\\python\.exe$")
    assert subprocess.run([m.PY, "-P", "-m", "pip", "--version"], capture_output=True).returncode == 0
    assert subprocess.run([m.PY, "-m", "pip", "--version"], capture_output=True).returncode == 77            # so the test would notice
