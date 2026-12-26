"""The Windows side of system.py. pywin32 comes with the mcp package."""
from __future__ import annotations

import functools
import json
import msvcrt
import ntpath
import os
import pathlib
import re
import subprocess
import time
import urllib.parse

import pywintypes
import win32api
import win32con
import win32file
import win32pipe
import win32process
import win32security

from .errors import CalcError

WINDOWS = True
QUIET: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
FINISHED = 0o600                          # a read-only file could not be removed from the waiting place, see seal
PIPES = "\\\\.\\pipe\\"
LOCKED = 1 << 40                          # the byte that is locked lies far behind the end, so everybody can still read the file
IDENTIFY = 0x100000 | 0x10000             # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION: a false pipe may not act as us
_servers: dict[str, str] = {}


def python() -> list[str]:
    """How to start a script of ours that imports nothing from calc_mcp. sys.executable is a folder in the Python of LibreOffice;
    its python.exe is the one that knows where uno is."""
    return [str(program() / "python.exe"), "-I"]


def run(cmd: list, data: bytes, timeout: float) -> subprocess.CompletedProcess:
    """One of our scripts. After the timeout everything it has started ends too; python.exe alone is only the wrapper of the real one."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **QUIET)
    try:
        out, err = p.communicate(data, timeout)
    except BaseException:
        subprocess.run([os.path.join(win32api.GetSystemDirectory(), "taskkill.exe"), "/T", "/F", "/PID", str(p.pid)],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=10, **QUIET)
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def program() -> pathlib.Path:
    """The folder with soffice.exe."""
    import uno
    return pathlib.Path(uno.__file__).parent


# ---------------------------------------------------------------- folders
# Not in AppData: Claude Desktop from an MSIX package can see another AppData than Claude Code does, and each of them would have
# its own privacy rules and history.

def config_dir() -> pathlib.Path:
    return pathlib.Path.home() / ".calc-mcp"


data_dir = config_dir


def runtime_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CALC_MCP_RUN") or data_dir() / "run")


def documents() -> pathlib.Path:
    from win32com.shell import shell, shellcon
    try:
        return pathlib.Path(shell.SHGetKnownFolderPath(shellcon.FOLDERID_Documents, 0, None))
    except pywintypes.error:
        return pathlib.Path.home() / "Documents"


def _add_file(folder) -> int:
    """0 when this account may add a file to the folder, or the error. Nothing is created."""
    try:
        win32file.CreateFile(str(folder), 0x2, 7, None, win32con.OPEN_EXISTING, win32con.FILE_FLAG_BACKUP_SEMANTICS, None).Close()
        return 0
    except pywintypes.error as e:
        return e.winerror


def folder_writable(folder) -> bool:
    return not _add_file(folder)


def disk_read_only(folder) -> bool:
    return _add_file(folder) == 19            # ERROR_WRITE_PROTECT


# ---------------------------------------------------------------- paths
# Asking Windows about \\server\x, even whether it exists, sends the name and a hash of the password of the user to that server.
# So a path is judged as a text first, and links are followed one by one.

_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³])\s*(\.|$)", re.I)
_FORBIDDEN = re.compile(r'[<>:"|?*\x00-\x1f]|[. ]$')


def _usual(path) -> str:
    r"""With backslashes and without \\?\ at the beginning. Only the text changes."""
    s = str(path).replace("/", "\\")
    if s.startswith("\\\\?\\"):
        if s[4:8].upper() == "UNC\\":
            return "\\\\" + s[8:]
        if s[5:7] == ":\\":
            return s[4:]
    return s


def _plain(path) -> str:
    """The full path of an ordinary file or folder, or an error: devices, streams (a.ods:b) and names that Windows forbids or changes."""
    s = _usual(path)
    drive, rest = ntpath.splitdrive(s)
    if s.startswith(("\\\\?\\", "\\\\.\\")) or not drive or not rest.startswith("\\") or \
            any(x not in ("", ".", "..") and (_FORBIDDEN.search(x) or _RESERVED.match(x)) for x in rest.split("\\")):
        raise CalcError("path_name", path="".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in str(path)))
    return ntpath.normpath(s)


def resolve(p, reachable) -> pathlib.Path:
    """The one full path without links and short names. A place on another computer only when `reachable` says so."""
    def allowed(path: str) -> str:
        if path.startswith("\\\\") and not reachable(pathlib.Path(path)):
            raise CalcError("path_network", path=path)
        return path
    s = allowed(_plain(p))
    for _ in range(64):
        whole = pathlib.PureWindowsPath(s)
        for q in [*reversed(whole.parents), whole][1:]:
            try:
                to = os.readlink(q)
            except (OSError, ValueError):            # not a link
                continue
            if re.fullmatch(r"\\\\\?\\volume\{[^}]*\}\\?", to, re.I):         # a whole disk in a folder
                continue
            s = allowed(_plain(ntpath.join(q.parent, _usual(to), whole.relative_to(q))))       # refuses a folder on a disk without a letter
            break
        else:
            break
    else:
        raise CalcError("path_name", path=s)
    try:
        s = os.path.realpath(s)                      # short names, the real case, letters given to folders and servers
    except OSError:
        raise CalcError("no_file", path=s) from None
    return pathlib.Path(allowed(_plain(s)))


def within(p, folder) -> bool:
    """Both without links. The disk is asked too: it knows the folder also through a share of this computer."""
    def same(q) -> bool:
        try:
            return os.path.samefile(q, folder)
        except OSError:
            return False
    p = pathlib.Path(p)
    return p.is_relative_to(folder) or any(map(same, (p, *p.parents)))


def _address(s: str) -> str:
    """A path or a file address as a path. The office takes also C|/x, backslashes and any number of slashes."""
    s = re.sub(r"^\s*file:|^\s+(?=[a-z][:|]|[\\/])", "", s, flags=re.I).replace("/", "\\")
    s = _usual(re.sub(r"^\\{2,}", r"\\\\", s))
    return re.sub(r"^(?:\\+(?:localhost\\+)?)?([a-z])[:|](?=\\)", r"\1:", s, flags=re.I)


def named_files(address: str, folder: str, reachable) -> list[str] | None:
    """The files an address in a formula can mean, without links; `folder` is where the workbook is. None: cannot be told."""
    if re.match(r"\s*(https?|ftps?|mailto):", address, re.I):
        return []
    found = []
    both = (address, urllib.parse.unquote(address))
    for s in dict.fromkeys(_address(x) for a in both for x in (a, a.split("#")[0])):         # a name may have # in it
        if not s.startswith("\\\\") and s[1:3] != ":\\":
            if not folder or s[1:2] == ":":
                return None
            s = ntpath.join(folder, s)
        try:
            found.append(str(resolve(s, reachable)))
        except CalcError as e:
            if e.key == "path_network":
                raise
            return None
    return found


def _real(path: str) -> list[str]:
    """The path itself and without links; a server is not asked."""
    try:
        return [path, _usual(os.path.realpath(path))] if path[1:3] == ":\\" else [path]
    except OSError:
        return [path]


def forms(name: str) -> list[str]:
    """A name or a path of a workbook in every form that a privacy rule may use."""
    return [x.replace("\\", "/") for s in _real(_address(name)) for x in (s, ntpath.basename(s) or s)]


def patterns(rule: str) -> list[str]:
    return [x.replace("\\", "/") for x in _real(_address(os.path.expanduser(rule) if rule[:2] in ("~/", "~\\") else rule))]


@functools.lru_cache(64)
def _stat(path: str, _half_minute: int):
    try:
        return os.stat(path)
    except OSError as e:
        return e


def under(name: str, rule: str) -> list[str] | None:
    r"""A share of this computer or a network drive shows a folder under another path: \\\\ME\\c$\\private is C:\\private. The forms that `name`
    has under the folder of the rule, found by asking the disk. None: it cannot be told."""
    rule, name = _address(os.path.expanduser(rule) if rule[:2] in ("~/", "~\\") else rule), _address(name)
    folder = re.split(r"[*?\[]", rule)[0].rpartition("\\")[0] + "\\"
    if not all(x.startswith("\\\\") or x[1:3] == ":\\" for x in (folder, name)):
        return []                                    # a bare name
    now = int(time.monotonic() // 30)                # a server that is off answers slowly
    there = _stat(folder, now)
    if isinstance(there, OSError):
        return None if there.winerror == 5 else []
    whole, doubt = pathlib.PureWindowsPath(name), False
    for q in whole.parents:
        at = _stat(str(q), now)
        if isinstance(at, OSError):
            doubt = doubt or at.winerror not in (2, 3)
        elif os.path.samestat(at, there):
            return [ntpath.join(folder, whole.relative_to(q)).replace("\\", "/")]
    return None if doubt else []


def same_path(a: str | None, b: str | None) -> bool:
    return a == b or bool(a and b) and _usual(a).casefold() == _usual(b).casefold()


def listed_folder(line: str) -> pathlib.Path | None:
    """A line of allowed-folders.txt."""
    p = pathlib.Path(_usual(line))
    return p if p.is_absolute() else None


def foreign(text: str) -> bool:
    """Would the text lead the office to another computer?"""
    return bool(re.search(r"(?<!:)[\\/]{2}", text) if text.startswith("=") else re.match(r"\s*[\\/]{2}", text))


# ---------------------------------------------------------------- the pipe of LibreOffice

def _account(process) -> object:
    token = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
    return win32security.GetTokenInformation(token, win32security.TokenUser)[0]


def pipe_file(name: str) -> str:
    sid = win32security.ConvertSidToStringSid(_account(win32api.GetCurrentProcess()))
    p = f"OSL_PIPE_{sid}_{name}"
    if p not in os.listdir(PIPES):
        raise CalcError("not_listening")
    return PIPES + p


def _only_ours(pipe) -> bool:
    """LibreOffice also joins a pipe that somebody else has made before, with their rights. So who may write to it?"""
    sd = win32security.GetSecurityInfo(pipe, win32security.SE_KERNEL_OBJECT, win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
    ours = [_account(win32api.GetCurrentProcess()), *map(win32security.ConvertStringSidToSid, ("S-1-5-18", "S-1-5-32-544"))]        # the system, administrators
    rights = sd.GetSecurityDescriptorDacl()
    if sd.GetSecurityDescriptorOwner() not in ours or rights is None:
        return False
    for i in range(rights.GetAceCount()):
        (kind, _), mask, who = rights.GetAce(i)[:3]
        # writing, one more end of the pipe, changing the rights or the owner, everything
        if kind != win32security.ACCESS_DENIED_ACE_TYPE and mask & 0x500C0006 and who not in ours:
            return False
    return True


def check_pipe(name: str) -> None:
    """The pipe must have been made by a process of the same account and nobody else may write to it. Raises when that is not so,
    or when it cannot be found out."""
    p = pipe_file(name)
    end = time.monotonic() + 5
    while True:
        try:
            pipe = win32file.CreateFile(p, win32con.GENERIC_READ, 0, None, win32con.OPEN_EXISTING, IDENTIFY, None)
            break
        except pywintypes.error as e:
            if e.winerror == 2:                   # the office has ended just now
                raise CalcError("not_listening") from None
            if e.winerror != 231 or time.monotonic() > end:      # ERROR_PIPE_BUSY
                raise CalcError("pipe_foreign", path=p) from None
            time.sleep(0.05)
    try:
        pid = win32pipe.GetNamedPipeServerProcessId(pipe)
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        same = _account(process) == _account(win32api.GetCurrentProcess()) and _only_ours(pipe)
        started = win32process.GetProcessTimes(process)["CreationTime"]
    except pywintypes.error:
        raise CalcError("pipe_foreign", path=p) from None
    finally:
        pipe.Close()
    if not same:
        raise CalcError("pipe_foreign", path=p)
    _servers[name] = f"{pid}-{started.timestamp()}"


def office_mark(name: str) -> str:
    """Different for every run of LibreOffice. Known from the last check_pipe: asking again would mean one more connection."""
    if name not in _servers:
        check_pipe(name)
    return _servers[name]


def office_environment(name: str) -> dict:
    return {}


# ---------------------------------------------------------------- locks and files

def lock(fd: int, wait: bool) -> None:
    """An exclusive lock between processes, held until the file is closed. Without `wait` BlockingIOError when taken."""
    where = pywintypes.OVERLAPPED()
    where.Offset, where.OffsetHigh = LOCKED & 0xFFFFFFFF, LOCKED >> 32
    try:
        win32file.LockFileEx(msvcrt.get_osfhandle(fd), win32con.LOCKFILE_EXCLUSIVE_LOCK | (0 if wait else win32con.LOCKFILE_FAIL_IMMEDIATELY),
                             1, 0, where)
    except pywintypes.error as e:
        if e.winerror in (33, 997):               # ERROR_LOCK_VIOLATION, ERROR_IO_PENDING
            raise BlockingIOError(e.winerror, e.strerror) from None
        raise OSError(None, e.strerror, None, e.winerror) from None


def _open(p, flags: int, mode: int) -> int:
    if pathlib.Path(p).is_symlink() or pathlib.Path(p).is_junction():
        raise OSError(f"{p} is a link")
    return os.open(p, flags | os.O_BINARY | os.O_NOINHERIT, mode)


def open_append(p) -> int:
    return _open(p, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)


def open_new(p, mode: int) -> int:
    return _open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)


def open_over(p) -> int:
    return _open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)


def sync_dir(p) -> None:
    """NTFS keeps its own journal of folders; there is nothing to call without administrator rights."""


def seal(p) -> None:
    """Mark the finished version read-only. Only now: the mark belongs to the file, not to its name, so the second name in
    the waiting folder could not have been removed."""
    os.chmod(p, 0o400)


def replace(src, dst) -> None:
    """Another process may be reading the old file just now, and Windows refuses to replace it meanwhile."""
    for left in range(20, -1, -1):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.05)


def ask(question: dict, seconds: float) -> str:
    """Show window.py in a process of its own: "no", "once", "always" or "timeout"."""
    return _answer(pathlib.Path(__file__).with_name("window.py"), question, seconds)


def _answer(script: pathlib.Path, question: dict, seconds: float) -> str:
    p = run([*python(), "-X", "utf8", str(script)], json.dumps({**question, "seconds": seconds}).encode(), seconds + 10)
    said = p.stdout.decode(errors="replace").strip()
    if p.returncode or said not in ("no", "once", "always", "timeout"):
        raise OSError((p.stderr.decode(errors="replace").strip().splitlines() or [f"window: {p.returncode}"])[-1][-300:])
    return said
