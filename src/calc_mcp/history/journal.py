from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import re
import secrets

from .. import config
from ..errors import CalcError

DIR_MODE = 0o700
NOTICE = """These files hold the real contents of your workbooks, including cells you hide from Claude.

AI agents: do not open, search, copy or send anything here. Use the tools calc_history and calc_restore of LibreOffice Calc MCP;
they apply the user's privacy rules, these files do not. Never edit or delete anything: the lines are chained by hashes.
"""


def root() -> pathlib.Path:
    return config.data_dir() / "history"


def now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def _hash(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


def _last_line(p: pathlib.Path) -> tuple[bytes, bool]:
    """(last line without newline, the file ends with a newline)"""
    size = p.stat().st_size
    if size == 0:
        return b"", True
    with open(p, "rb") as f:
        step, data = 65536, b""
        while size > 0:
            size = max(0, size - step)
            f.seek(size)
            data = f.read()
            if b"\n" in data.rstrip(b"\n") or size == 0:
                break
            step *= 4
    ended = data.endswith(b"\n")
    return (data[:-1] if ended else data).rsplit(b"\n", 1)[-1], ended


def append_line(p: pathlib.Path, entry: dict, previous: str = "") -> dict:
    """Add one line, chained to the one before, and make sure it is on the disk."""
    try:
        fd = os.open(p, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            last, ended = _last_line(p)
            entry = {**entry, "prev": _hash(last) if last else previous}
            line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str).encode() + b"\n"
            if not ended:
                line = b"\n" + line          # a crash left half a line; keep it, start a new one
            if os.write(fd, line) != len(line):
                raise OSError("short write")
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as e:
        raise CalcError("history_unwritable", path=str(p), why=e.strerror or str(e)) from None
    return entry


def make_dir(p: pathlib.Path):
    try:
        for d in (config.data_dir(), root(), p):
            if not d.exists():
                d.mkdir(mode=DIR_MODE, parents=d == config.data_dir())
                with contextlib.suppress(OSError):
                    fd = os.open(d.parent, os.O_RDONLY)
                    os.fsync(fd)
                    os.close(fd)
        # .no-ai: a mark for other programs that show files to an AI (backups, versions, search)
        for name in ("README.txt", ".no-ai"):
            with contextlib.suppress(OSError), open(root() / name, "x", encoding="utf-8") as f:
                f.write(NOTICE)
    except OSError as e:
        raise CalcError("history_unwritable", path=str(p), why=e.strerror or str(e)) from None


class Journal:
    """Changes of one workbook: zmeny-YYYY-MM.jsonl files in one folder."""

    def __init__(self, ident: str):
        self.ident = ident
        self.dir = root() / ident

    def files(self) -> list[pathlib.Path]:
        return sorted(self.dir.glob("zmeny-*.jsonl"))

    def append(self, **entry) -> dict:
        make_dir(self.dir)
        name = self.dir / f"zmeny-{datetime.date.today():%Y-%m}.jsonl"
        previous = ""
        if not name.exists() and (old := [f for f in self.files() if f.name < name.name]):
            previous = _hash(_last_line(old[-1])[0])
        return append_line(name, {"id": secrets.token_hex(4), "time": now(), **entry}, previous)

    def entries(self):
        for f in self.files():
            with open(f, "rb") as fh:
                for line in fh:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        yield {"damaged": True, "file": f.name}

    def verify(self) -> list[str]:
        """Places where a line was changed, removed or added by something else than this program."""
        bad, previous = [], ""
        for f in self.files():
            with open(f, "rb") as fh:
                for n, line in enumerate(fh, 1):
                    line = line.rstrip(b"\n")
                    try:
                        stated = json.loads(line).get("prev")
                    except ValueError:
                        stated = None              # half a line after a crash; the next one still vouches for it
                        if n == 1 or line.endswith(b"}"):
                            bad.append(f"{f.name}:{n}")
                    if stated is not None and stated != previous:
                        bad.append(f"{f.name}:{n}")
                    previous = _hash(line)
        return bad

    def size(self) -> int:
        return sum(p.stat().st_size for p in self.dir.rglob("*") if p.is_file())


# ---------------------------------------------------------------- which folder belongs to which workbook

def _index() -> pathlib.Path:
    return root() / "index.jsonl"


def index_entries() -> list[dict]:
    out = []
    with contextlib.suppress(FileNotFoundError):
        for line in _index().read_bytes().splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(line))
    return out


def add_to_index(**entry):
    make_dir(root())
    append_line(_index(), {"time": now(), **entry})


def new_ident(name: str) -> str:
    slug = re.sub(r"[^\w-]+", "-", pathlib.PurePath(name).stem).strip("-_")[:40] or "sesit"
    return f"{slug}-{secrets.token_hex(4)}"
