"""One writer at a time across all LibreOffice Calc MCP processes (Claude Desktop, Claude Code, ...)."""
from __future__ import annotations


import pathlib
import time

from . import system
from .ctx import block
from .errors import CalcError

def _dir() -> pathlib.Path:
    d = system.runtime_dir()                  # never rename it: servers with different names would not see each other
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def try_lock(name: str):
    """An exclusive lock held until the returned file is closed, or None when taken."""
    f = open(_dir() / f"{name}.lock", "a")
    try:
        system.lock(f.fileno(), wait=False)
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
