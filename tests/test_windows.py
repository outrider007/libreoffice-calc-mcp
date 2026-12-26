"""Only on Windows: who is at the other end of the pipe, the question window that fails, files of the history."""
import os
import stat
import subprocess
import sys
import time

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

import pywintypes  # noqa: E402
import win32pipe  # noqa: E402

from calc_mcp import bridge, confirm, system, windows  # noqa: E402
from calc_mcp.errors import CalcError  # noqa: E402
from calc_mcp.history import journal, versions  # noqa: E402


def name_of(pipe: str) -> str:
    import win32api
    import win32security
    return windows.PIPES + f"OSL_PIPE_{win32security.ConvertSidToStringSid(windows._account(win32api.GetCurrentProcess()))}_{pipe}"


def test_no_network_port(link, box):
    pid = windows.office_mark(box.pipe).split("-")[0]
    assert "soffice.bin" in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, encoding="oem").stdout
    ports = subprocess.run(["netstat", "-ano"], capture_output=True, encoding="oem").stdout.splitlines()
    assert ports and not [x for x in ports if x.split()[-1:] == [pid]]


def test_pipe_of_the_same_account(link, box):
    system.check_pipe(box.pipe)
    with pytest.raises(CalcError) as e:
        system.check_pipe("nobody_here")
    assert e.value.key == "not_listening"


def test_pipe_of_another_account_is_refused():
    """A real one: the pipe has our name, but a process of the system account holds it."""
    pipe = name_of("calc_test_foreign").removeprefix(windows.PIPES)
    script = f"$p = New-Object IO.Pipes.NamedPipeServerStream '{pipe}', 'InOut', 4; Start-Sleep 25"
    task = "calc_test_foreign"
    subprocess.run(["powershell", "-NoProfile", "-Command", f"""
$a = New-ScheduledTaskAction -Execute powershell.exe -Argument "-NoProfile -Command `"{script.replace('$', '`$')}`""
Register-ScheduledTask -Force {task} -Action $a -User 'NT AUTHORITY\\SYSTEM' | Out-Null; Start-ScheduledTask {task}"""], check=True, capture_output=True)
    try:
        end = time.time() + 15
        while pipe not in os.listdir(windows.PIPES):
            assert time.time() < end, "the foreign pipe did not appear"
            time.sleep(0.1)
        with pytest.raises(CalcError) as e:
            bridge.check_pipe("calc_test_foreign")
        assert e.value.key == "pipe_foreign"
    finally:
        subprocess.run(["powershell", "-NoProfile", "-Command", f"Stop-ScheduledTask {task}; Unregister-ScheduledTask -Confirm:$false {task}"], capture_output=True)


def test_pipe_whose_owner_cannot_be_found(monkeypatch):
    def refuse(*a):
        raise pywintypes.error(5, "OpenProcess", "Access is denied")
    pipe = win32pipe.CreateNamedPipe(name_of("calc_test_own"), win32pipe.PIPE_ACCESS_DUPLEX, 0, 4, 0, 0, 0, None)
    try:
        bridge.check_pipe("calc_test_own")
        monkeypatch.setattr(windows.win32api, "OpenProcess", refuse)
        with pytest.raises(CalcError) as e:
            bridge.check_pipe("calc_test_own")
        assert e.value.key == "pipe_foreign"
    finally:
        pipe.Close()


def test_window_that_fails_means_no(monkeypatch, tmp_path):
    bad = tmp_path / "bad.py"
    for body, wanted in (("raise SystemExit('rozbité')", "rozbité"), ("print('yes')", "0"), ("", "0")):
        bad.write_text(body, "utf-8")
        monkeypatch.setattr(system, "ask", lambda q, s: windows._answer(bad, q, s))
        with pytest.raises(CalcError) as e:
            confirm.ask("Smí se to?", None)
        assert e.value.key == "confirm_window" and wanted in str(e.value)


def test_history_files(tmp_path):
    p = tmp_path / "x.jsonl"
    journal.append_line(p, {"a": "řádek\r\n"})
    journal.append_line(p, {"a": 2})
    assert p.read_bytes().count(b"\n") == 2 and b"\r" not in p.read_bytes()          # what is hashed is what is on the disk
    link = tmp_path / "link.jsonl"
    link.symlink_to(p)
    with pytest.raises(CalcError):
        journal.append_line(link, {"a": 3})


def test_finished_version_is_read_only(doc, tools):
    tools.ok("calc_write", range="A1", values=[[1]])
    found = [p for d in journal.root().iterdir() if d.is_dir() for p in versions.folder(journal.Journal(d.name)).iterdir()]
    assert found and not any(p.stat().st_mode & stat.S_IWRITE for p in found)


def test_folder_rights(tmp_path):
    assert system.folder_writable(tmp_path) and not list(tmp_path.iterdir())
    subprocess.run(["icacls", str(tmp_path), "/deny", f"{os.environ['USERNAME']}:(WD)"], check=True, capture_output=True)
    try:
        assert not system.folder_writable(tmp_path) and not system.disk_read_only(tmp_path)
    finally:
        subprocess.run(["icacls", str(tmp_path), "/remove:d", os.environ["USERNAME"]], check=True, capture_output=True)


def test_backslash_in_the_settings_is_explained(tmp_path, monkeypatch):
    from calc_mcp import config
    f = tmp_path / "config.toml"
    f.write_text('folders = ["C:\\Users\\jana"]\n', "utf-8")
    monkeypatch.setenv("CALC_MCP_CONFIG", str(f))
    with pytest.raises(CalcError, match="C:/Users"):
        config.load()


def test_pipe_that_others_may_write_to():
    """Made by another account before the office started, which then joins it with the foreign rights."""
    import win32security
    for rights, good in (("D:(A;;GA;;;OW)(A;;GR;;;WD)", False), ("D:(A;;GA;;;WD)", False), ("D:(A;;GRGW;;;BU)", False), ("D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GR;;;WD)(A;;GR;;;AN)", True)):
        sa = win32security.SECURITY_ATTRIBUTES()
        sa.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(rights, 1)
        pipe = win32pipe.CreateNamedPipe(name_of("calc_test_rights"), win32pipe.PIPE_ACCESS_DUPLEX, 0, 4, 0, 0, 0, sa)
        try:
            if good:
                bridge.check_pipe("calc_test_rights")
            else:
                with pytest.raises(CalcError) as e:
                    bridge.check_pipe("calc_test_rights")
                assert e.value.key == "pipe_foreign", rights
        finally:
            pipe.Close()


def test_no_program_from_the_current_folder(tmp_path):
    """Claude Code starts the server in the folder of the project, and there may be anything."""
    import shutil
    from calc_mcp import syntax
    shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"), tmp_path / "taskkill.exe")
    before = {p for p in _processes("soffice.bin")}
    p = subprocess.run([*system.python(), syntax.__file__], input=b'{"M": "Sub A\\nEnd Sub", "N": "Sub B("}', capture_output=True, cwd=tmp_path, timeout=60)
    assert p.returncode == 0 and b'"N"' in p.stdout and b'"M"' not in p.stdout, p.stderr
    time.sleep(1)
    assert set(_processes("soffice.bin")) <= before, "the office of the check is still alive"


def _processes(name: str) -> list[str]:
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {name}"], capture_output=True, encoding="oem").stdout
    return [x.split('","')[1] for x in out.splitlines() if x.startswith('"')]


def test_timeout_ends_everything(tmp_path):
    slow = tmp_path / "slow.py"
    slow.write_text(f"import os, subprocess, time\nopen(r'{tmp_path / 'pid'}', 'w').write(str(os.getpid()))\ntime.sleep(60)", "utf-8")
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        system.run([*system.python(), str(slow)], b"", 3)
    assert time.monotonic() - start < 10
    time.sleep(0.5)
    assert (tmp_path / "pid").read_text() not in _processes("python.exe") + _processes("python.bin")
