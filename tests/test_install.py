"""The installer on a made-up home folder: what it changes, it puts back."""
import importlib.util
import json
import pathlib
import subprocess

import pytest

XCU = '<?xml version="1.0"?>\n<oor:items>\n<item oor:path="/x"><prop oor:name="y"><value>1</value></prop></item>\n</oor:items>\n'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("install", pathlib.Path(__file__).parent.parent / "scripts/install.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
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
    assert json.loads(m.DESKTOP.read_text())["mcpServers"]["libreoffice-calc"]["args"] == ["-m", "calc_mcp"]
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
