"""One writer at a time across all LibreOffice Calc MCP processes (Claude Desktop, Claude Code, ...)."""
from __future__ import annotations


import fcntl
import os
import pathlib
import time

from .ctx import block
from .errors import CalcError

FOLDER = "calc-mcp"                       # never rename it: servers with different names would not see each other


def _dir() -> pathlib.Path:
    d = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / FOLDER
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def try_lock(name: str):
    """An exclusive lock held until the returned file is closed, or None when taken."""
    f = open(_dir() / f"{name}.lock", "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        f.close()
        return None
    except BaseException:
        f.close()
        raise


@block
def writer(wait: float = 10.0):
    end = time.monotonic() + wait
    while (f := try_lock("write")) is None:
        if time.monotonic() > end:
            raise CalcError("busy")
        time.sleep(0.05)
    try:
        yield
    finally:
        f.close()
