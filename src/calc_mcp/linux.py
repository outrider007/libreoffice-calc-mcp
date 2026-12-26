"""The Linux side of system.py: the pipe, locks, files and folders."""
from __future__ import annotations

import fcntl
import os
import pathlib
import stat
import subprocess
import sys
import urllib.parse

from .errors import CalcError

WINDOWS = False
QUIET: dict = {}                          # extra arguments for subprocess, so that no console window opens
FINISHED = 0o400                          # mode of a stored version while it is being written


def python() -> list[str]:
    """How to start a script of ours that imports nothing from calc_mcp."""
    return [sys.executable, "-I"]


# ---------------------------------------------------------------- folders

def config_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config") / "calc-mcp"


def data_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share") / "calc-mcp"


def runtime_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "calc-mcp"


def documents() -> pathlib.Path:
    try:
        d = subprocess.run(["xdg-user-dir", "DOCUMENTS"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        d = ""
    return pathlib.Path(d or "~/Documents").expanduser()


def folder_writable(folder) -> bool:
    return os.access(folder, os.W_OK | os.X_OK)


def disk_read_only(folder) -> bool:
    return bool(os.statvfs(folder).f_flag & os.ST_RDONLY)


def run(cmd: list, data: bytes, timeout: float) -> subprocess.CompletedProcess:
    """One of our scripts. After the timeout it may clean up what it has started."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = p.communicate(data, timeout)
    except BaseException:
        p.terminate()
        try:
            p.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


# ---------------------------------------------------------------- paths

def resolve(p, reachable) -> pathlib.Path:
    """Without links. `reachable` matters on Windows only."""
    return pathlib.Path(p).resolve()


def within(p, folder) -> bool:
    """Both without links."""
    return pathlib.Path(p).is_relative_to(folder)


def named_files(address: str, folder: str, reachable) -> list[str] | None:
    """The files an address in a formula can mean, without links; `folder` is where the workbook is. None: cannot be told."""
    parts = urllib.parse.urlsplit(address)
    if parts.scheme not in ("", "file"):
        return []
    path = urllib.parse.unquote(parts.path or address)
    return [os.path.realpath(path if path.startswith("/") else os.path.join(folder or "/", path))]


def forms(name: str) -> list[str]:
    """A name or a path of a workbook in every form that a privacy rule may use."""
    return [name, os.path.realpath(name)] if name.startswith("/") else [name]


def patterns(rule: str) -> list[str]:
    return [os.path.expanduser(rule)]


def under(name: str, rule: str) -> list[str] | None:
    """Windows only: forms() is enough here."""
    return []


def same_path(a: str | None, b: str | None) -> bool:
    return a == b


def listed_folder(line: str) -> pathlib.Path | None:
    """A line of allowed-folders.txt."""
    return pathlib.Path(line) if line.startswith("/") else None


def foreign(text: str) -> bool:
    """Would the text lead the office to another computer?"""
    return False


# ---------------------------------------------------------------- the pipe of LibreOffice

def pipe_file(name: str) -> pathlib.Path:
    for d in ("/tmp", "/var/tmp"):
        p = pathlib.Path(d) / f"OSL_PIPE_{os.getuid()}_{name}"
        if os.path.lexists(p):
            return p
    raise CalcError("not_listening")


def check_pipe(name: str) -> None:
    """The pipe is a socket file that belongs to the user. Raises when it is not really theirs."""
    p = pipe_file(name)
    st = os.lstat(p)
    if st.st_uid != os.getuid() or not stat.S_ISSOCK(st.st_mode) or st.st_mode & 0o022:
        raise CalcError("pipe_unsafe", path=str(p))


def office_mark(name: str) -> str:
    """Different for every run of LibreOffice."""
    st = os.stat(pipe_file(name))
    return f"{st.st_ino}-{st.st_mtime_ns}"


def office_environment(name: str) -> dict:
    """What the LibreOffice that listens on the pipe was started with, or nothing when it cannot be read."""
    path = str(pipe_file(name))
    nodes = {f"socket:[{x[6]}]" for line in pathlib.Path("/proc/net/unix").read_text(errors="replace").splitlines()
             if len(x := line.split(None, 7)) == 8 and x[7] == path}
    for p in pathlib.Path("/proc").glob("[0-9]*"):
        try:
            if p.stat().st_uid == os.getuid() and any(os.readlink(f) in nodes for f in (p / "fd").iterdir()):
                return dict(x.split("=", 1) for x in os.fsdecode((p / "environ").read_bytes()).split("\0") if "=" in x)
        except OSError:
            continue                             # ended meanwhile, or not ours to read
    return {}


# ---------------------------------------------------------------- locks and files

def lock(fd: int, wait: bool) -> None:
    """An exclusive lock between processes, held until the file is closed. Without `wait` BlockingIOError when taken."""
    fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))


def open_append(p) -> int:
    return os.open(p, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)


def open_new(p, mode: int) -> int:
    return os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, mode)


def open_over(p) -> int:
    return os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)


def sync_dir(p) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def seal(p) -> None:
    """The version is complete in its place. Here it has been read-only from the start (FINISHED)."""


replace = os.replace
