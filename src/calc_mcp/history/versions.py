from __future__ import annotations

import datetime
import hashlib
import io
import os
import pathlib
import re
import time
import zipfile
import zlib

from .. import config
from ..errors import CalcError
from ..sheets import dump
from .journal import Journal, make_dir

NAME = re.compile(r"\d{8}-\d{6}-[0-9a-f]{16}\.ods$")


def fingerprint(data: bytes) -> str:
    """Hash of what the workbook holds. The file itself differs every time (dates, window position)."""
    h = hashlib.sha256()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in sorted(z.namelist()):
            if n in ("meta.xml", "settings.xml") or n.startswith(("Thumbnails/", "Configurations2/")) or n.endswith("/"):
                continue
            h.update(n.encode() + b"\0" + hashlib.sha256(z.read(n)).digest())
    return h.hexdigest()[:16]


def folder(j: Journal) -> pathlib.Path:
    return j.dir / "verze"


def names(j: Journal) -> list[str]:
    d = folder(j)
    return sorted(p.name for p in d.iterdir() if NAME.match(p.name)) if d.is_dir() else []


def _whole(p: pathlib.Path, mark: str) -> bool:
    """Does the file really hold what its name says? A full disk or a kill could have cut it."""
    try:
        return fingerprint(p.read_bytes()) == mark
    except (OSError, ValueError, EOFError, zipfile.BadZipFile, zlib.error):
        return False


def _write(p: pathlib.Path, data: bytes):
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o400)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def save(link, doc, j: Journal) -> str:
    """Store the workbook as it is now; returns the version name. The same contents are stored once."""
    data = dump(link, doc)
    mark = fingerprint(data)
    for n in reversed(names(j)):
        if n.endswith(f"-{mark}.ods") and _whole(folder(j) / n, mark):
            return n
    make_dir(j.dir)
    make_dir(folder(j))

    def free() -> pathlib.Path:
        while (p := folder(j) / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{mark}.ods").exists():
            time.sleep(0.1)                      # a cut file from this very second
        return p
    # Written elsewhere and linked into place when complete: in a locked folder (chattr +a) nothing can be renamed or removed.
    waiting = config.data_dir() / "state" / f"version-{os.getpid()}"
    try:
        waiting.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        waiting.unlink(missing_ok=True)
        try:
            _write(waiting, data)
            target = free()
            try:
                os.link(waiting, target)
            except OSError:                      # a file system without hard links
                _write(target, data)
        finally:
            waiting.unlink(missing_ok=True)
        fd = os.open(folder(j), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as e:
        raise CalcError("history_unwritable", path=str(folder(j)), why=e.strerror or str(e)) from None
    return target.name


def load(j: Journal, name: str) -> bytes:
    if not NAME.match(name) or name not in names(j):
        raise CalcError("no_version", name=name)
    return (folder(j) / name).read_bytes()
