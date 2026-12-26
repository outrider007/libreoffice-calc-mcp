"""Where on the disk the tools may go.

The user's Documents folder (or `folders` in the settings) is free. Any other place is a question to the user, who can allow
the whole folder for good. A folder only the administrator may write to needs their password as well: the system asks for it
in its own window (polkit) and nobody else ever sees it.
"""
from __future__ import annotations

import filecmp
import logging
import os
import pathlib
import subprocess
import tempfile

from . import config, system
from .errors import CalcError
from .i18n import t

log = logging.getLogger("calc_mcp")
PKEXEC = "/usr/bin/pkexec"
# Never replaces a file and never goes through a link at the end; the new file belongs to the user.
COPY = ("/usr/bin/cp", "--update=none-fail", "--no-target-directory", "--no-dereference", "--preserve=ownership", "--")
SECONDS = 90
HEADER = """\
# Folders where Claude may open and store files without asking. You allowed them in the window with the question.
# One folder per line; delete a line to be asked again. / Slozky povolene v okne s dotazem; smazanim radku povoleni zrusis.
"""


def free(cfg: config.Config) -> list[pathlib.Path]:
    """The folders from the settings; without them the user's Documents folder."""
    if cfg.folders:
        return cfg.folder_paths()
    p = system.documents().resolve()
    return [p] if p != pathlib.Path.home().resolve() else []


def find(path: str, kinds, mine: bool = False) -> pathlib.Path:
    """The full path without links. Never the history or the settings, and only these kinds of files.
    `mine`: the user has the file open, so on Windows it may be on another computer."""
    p = pathlib.Path(path).expanduser()
    if not p.is_absolute():
        if not (places := free(config.load())):
            raise CalcError("folder_full_path", path=shown(p))
        p = places[0] / p
    p = system.resolve(p, anywhere if mine else reachable)       # follows links, so a link cannot lead elsewhere unnoticed
    if any(system.within(p, d) for d in (config.data_dir().resolve(), config.path().parent.resolve())):
        raise CalcError("folder_own", path=shown(p))
    if p.suffix.lower() not in kinds:
        raise CalcError("file_kind", path=shown(p.name), kinds=", ".join(sorted(kinds)))
    return p


def allowed(path, kinds, granted: pathlib.Path | None = None) -> pathlib.Path:
    """The same, when it is in a free folder or the user has just agreed to this very file (`granted`)."""
    p = find(str(path), kinds)
    if p != granted and not known(p):
        raise CalcError("folder", path=shown(p))
    return p


def known(p: pathlib.Path) -> bool:
    if any(p.is_relative_to(d) for d in free(config.load())):
        return True
    return any(p.parent == d or (not alone(d) and p.is_relative_to(d)) for d in _remembered())


def reachable(p: pathlib.Path) -> bool:
    """For a path to another computer on Windows, before anything there is touched: has the user allowed the folder?"""
    return any(p.is_relative_to(pathlib.Path(f).expanduser()) for f in config.load().folders) or known(p)


def anywhere(p: pathlib.Path) -> bool:
    return True


def alone(folder: pathlib.Path) -> bool:
    """Allowed for good without its subfolders: home, /, /mnt, C:\\Users and such, where one click would open nearly everything."""
    return len(folder.parts) <= 2 or pathlib.Path.home().resolve().is_relative_to(folder)


def _list() -> pathlib.Path:
    return config.path().parent / "allowed-folders.txt"


def _remembered() -> list[pathlib.Path]:
    try:
        lines = _list().read_text("utf-8", "surrogateescape").split("\n")
    except OSError:
        return []
    return [p for x in lines if (p := system.listed_folder(x))]


def remember(folder: pathlib.Path) -> bool:
    if "\n" in str(folder) or "\r" in str(folder):
        return False
    f = _list()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        old = f.read_text("utf-8", "surrogateescape") if f.exists() else None
        start = HEADER if old is None else "" if old.endswith("\n") or not old else "\n"      # edited by hand
        with f.open("a", encoding="utf-8", errors="surrogateescape", newline="") as out:
            out.write(f"{start}{folder}\n")
    except OSError:
        log.warning("the allowed folder cannot be stored", exc_info=True)
        return False
    return True


def shown(p) -> str:
    """A path for the eyes of the user: no line breaks or invisible characters that could make it look like another one."""
    return "".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in str(p))


# ---------------------------------------------------------------- folders of the administrator

def writable(p: pathlib.Path) -> bool:
    """May this account make the file? False: only the administrator. Raises when not even they could."""
    folder = p.parent
    if folder.is_dir():
        if system.folder_writable(folder):
            return True
        if system.disk_read_only(folder):
            raise CalcError("folder_read_only", path=shown(folder))
        if system.WINDOWS or not os.access(PKEXEC, os.X_OK):
            raise CalcError("root_windows" if system.WINDOWS else "root_missing", path=shown(folder))
        return False
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    if not folder.is_dir() or not system.folder_writable(folder):
        raise CalcError("folder_missing", path=shown(p.parent))
    return True


def as_administrator(src: pathlib.Path, p: pathlib.Path) -> bool:
    """Copy one finished file to a new place after the user has typed the password into the window of the system.
    True when the new file belongs to them."""
    src.chmod(0o644)
    with tempfile.TemporaryDirectory(prefix="calc-mcp-") as d:       # an older cp would fail only after the password
        try:
            r = subprocess.run([*COPY, str(src), f"{d}/x"], capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise CalcError("root_failed", path=shown(p), why=str(e)) from None
        if r.returncode:
            raise CalcError("root_failed", path=shown(p), why=_said(r.stderr))
    env = {k: v for k, v in os.environ.items() if k in ("LANG", "LC_ALL", "LC_MESSAGES")} | {"PATH": "/usr/bin"}
    try:
        run = subprocess.Popen([PKEXEC, "--disable-internal-agent", *COPY, str(src), str(p)], env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError as e:
        raise CalcError("root_failed", path=shown(p), why=str(e)) from None
    try:
        err = run.communicate(timeout=SECONDS)[1]
    except subprocess.TimeoutExpired:
        try:
            run.kill()
        except PermissionError:                  # the password was right just now and the copying has begun
            pass
        err = run.communicate()[1]
        if run.returncode < 0:
            raise CalcError("root_timeout", path=shown(p), seconds=SECONDS) from None
    if run.returncode == 126:
        raise CalcError("root_denied", path=shown(p))
    if run.returncode == 127:                    # KDE ends like this also when the user closes the window
        raise CalcError("root_refused", path=shown(p), why=_said(err).replace("This incident has been reported.", "").strip())
    if run.returncode and not _same(src, p):     # some disks cannot give the file to the user; it is complete anyway
        raise CalcError("root_failed", path=shown(p), why=_said(err) or str(run.returncode))
    try:
        return p.stat().st_uid == os.getuid()
    except OSError:                              # a folder we cannot look into
        return True


def _same(a: pathlib.Path, b: pathlib.Path) -> bool:
    try:
        return not b.is_symlink() and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _said(err: bytes) -> str:
    return " ".join(err.decode(errors="replace").split())[-300:]
