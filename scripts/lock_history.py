#!/usr/bin/python3 -I
"""Make the LibreOffice Calc MCP history impossible to change or delete for the account it is written from.

    sudo /usr/bin/python3 -I scripts/lock_history.py --test      try it in a temporary folder and clean up
    sudo /usr/bin/python3 -I scripts/lock_history.py --install   lock now, and new files every minute
    sudo /usr/bin/python3 -I scripts/lock_history.py --unlock    remove the locks and the service
         /usr/bin/python3 -I scripts/lock_history.py --dry-run   only show what would be locked (no root)

Folders and *.jsonl files get the attribute "append only" (chattr +a), finished versions "immutable" (+i).
LibreOffice Calc MCP can go on adding, but neither it nor any other program of the same account can delete, rename or
rewrite anything. Only root can take the locks off.

It runs as root over folders another account controls, so it never follows links: every step is opened
relative to the folder above it, and only that account's own ordinary files are touched.
"""
import argparse
import array
import fcntl
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time

GETFLAGS, SETFLAGS = 0x80086601, 0x40086602
APPEND, IMMUTABLE = 0x20, 0x10
JOURNAL = re.compile(r"(zmeny-\d{4}-\d{2}|index)\.jsonl$")
VERSION = re.compile(r"\d{8}-\d{6}-[0-9a-f]{16}\.ods$")
SETTLED = 10                      # seconds without a change before a version counts as finished
HOME = "/usr/local/lib/calc-mcp"
UNITS = "/etc/systemd/system"

SERVICE = """[Unit]
Description=Lock the LibreOffice Calc MCP history of {user} against changes
ConditionPathExists={folder}

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I {home}/lock_history.py --lock {folder} --uid {uid}
CapabilityBoundingSet=CAP_LINUX_IMMUTABLE CAP_FOWNER CAP_DAC_READ_SEARCH
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths={folder}
PrivateNetwork=yes
PrivateDevices=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=none
RestrictNamespaces=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
"""

TIMER = """[Unit]
Description=Lock new files of the LibreOffice Calc MCP history every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=10s

[Install]
WantedBy=timers.target
"""


def flags(fd, add=0, remove=0):
    buf = array.array("L", [0])
    fcntl.ioctl(fd, GETFLAGS, buf)
    old = buf[0] & 0xFFFFFFFF
    new = (old | add) & ~remove
    if new != old:
        fcntl.ioctl(fd, SETFLAGS, array.array("L", [new]))
    return new != old


def walk(folder, uid):
    """(path, fd, kind) for everything that belongs to the history; kind: dir, journal, version"""
    top = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    todo = [(folder, top, 0)]
    while todo:
        path, fd, depth = todo.pop()
        try:
            if os.fstat(fd).st_uid != uid:
                continue
            for name in sorted(os.listdir(fd)):
                try:
                    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                except OSError:
                    continue                     # a link, or gone meanwhile
                st = os.fstat(child)
                where = f"{path}/{name}"
                if stat.S_ISDIR(st.st_mode) and st.st_uid == uid and depth < 2:
                    todo.append((where, child, depth + 1))
                    continue
                try:
                    if stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_nlink == 1:
                        if JOURNAL.match(name):
                            yield where, child, "journal"
                        elif VERSION.match(name) and st.st_size and time.time() - st.st_mtime > SETTLED:
                            yield where, child, "version"
                finally:
                    os.close(child)
            yield path, fd, "dir"
        finally:
            os.close(fd)


def lock(folder, uid, dry=False):
    n = 0
    for path, fd, kind in walk(folder, uid):
        if dry:
            print("+i" if kind == "version" else "+a", path)
        else:
            n += flags(fd, add=IMMUTABLE if kind == "version" else APPEND)
    return n


def unlock(folder, uid):
    # from the top down: walk() yields a folder after its files, which is fine for flags
    return sum(flags(fd, remove=IMMUTABLE | APPEND) for _, fd, _ in walk(folder, uid))


def as_user(uid, gid, fn):
    """Run fn as the ordinary account; returns the error it got, or None."""
    r, w = os.pipe()
    pid = os.fork()
    if not pid:
        os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)
        try:
            fn()
            os.write(w, b"ok")
        except OSError as e:
            os.write(w, (e.strerror or "error").encode())
        os._exit(0)
    os.close(w)
    text = os.read(r, 200).decode()
    os.close(r)
    os.waitpid(pid, 0)
    return None if text == "ok" else text


def test(user, near):
    """Everything the lock promises, tried in a folder of its own on the same file system."""
    uid, gid = user.pw_uid, user.pw_gid
    base = tempfile.mkdtemp(prefix="calc-mcp-lock-test-", dir=near)
    os.chown(base, uid, gid)
    h = f"{base}/history"
    j, v = f"{h}/x/zmeny-2026-01.jsonl", f"{h}/x/verze/20260101-000000-0123456789abcdef.ods"

    def make():
        os.makedirs(f"{h}/x/verze")
        for p in (j, v):
            with open(p, "w") as f:
                f.write("line\n")
        os.utime(v, (1, 1))
        os.symlink("/etc/passwd", f"{h}/x/verze/20260101-000000-aaaaaaaaaaaaaaaa.ods")

    def write(p, mode, text="more\n"):
        def go():
            with open(p, mode) as f:
                f.write(text)
        return go
    ok = True

    def check(name, error, wanted):
        nonlocal ok
        good = (error is None) == wanted
        ok = ok and good
        print("  OK  " if good else " FAIL ", name, "" if error is None else f"({error})")
    try:
        as_user(uid, gid, make)
        lock(h, uid)
        check("adding a line to the record works", as_user(uid, gid, write(j, "a")), True)
        check("a new month's file can be created", as_user(uid, gid, write(f"{h}/x/zmeny-2026-02.jsonl", "a")), True)
        check("a new version can be created", as_user(uid, gid, write(f"{h}/x/verze/20260102-000000-0123456789abcdef.ods", "x")), True)
        check("rewriting the record is refused", as_user(uid, gid, write(j, "r+")), False)
        check("emptying the record is refused", as_user(uid, gid, lambda: os.truncate(j, 0)), False)
        check("deleting the record is refused", as_user(uid, gid, lambda: os.unlink(j)), False)
        check("renaming the record is refused", as_user(uid, gid, lambda: os.rename(j, j + "x")), False)
        check("changing a version is refused", as_user(uid, gid, lambda: (os.chmod(v, 0o600), write(v, "w")())), False)
        check("deleting a version is refused", as_user(uid, gid, lambda: os.unlink(v)), False)
        check("renaming the whole history is refused", as_user(uid, gid, lambda: os.rename(h, h + "x")), False)
        fd = os.open("/etc/passwd", os.O_RDONLY)
        buf = array.array("L", [0])
        fcntl.ioctl(fd, GETFLAGS, buf)
        os.close(fd)
        check("a planted link does not lock a foreign file", "locked" if buf[0] & (IMMUTABLE | APPEND) else None, True)
    finally:
        unlock(h, uid)
        subprocess.run(["rm", "-rf", "--one-file-system", base], check=False)
    return ok


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = p.add_mutually_exclusive_group(required=True)
    for name in ("--test", "--install", "--unlock", "--dry-run"):
        what.add_argument(name, action="store_true")
    what.add_argument("--lock", metavar="FOLDER", help="used by the service")
    p.add_argument("--uid", type=int)
    a = p.parse_args()
    if a.lock:
        print(lock(a.lock, a.uid), "newly locked")
        return 0
    user = pwd.getpwuid(int(os.environ.get("SUDO_UID") or os.getuid()))
    data = f"{user.pw_dir}/.local/share/calc-mcp"
    folder = f"{data}/history"
    if a.dry_run:
        lock(folder, user.pw_uid, dry=True)
        return 0
    if os.geteuid() or not user.pw_uid:
        sys.exit("Run it with sudo from your own account.")
    if a.test:
        return 0 if test(user, data) else 1
    if not os.path.isdir(folder):
        sys.exit(f"There is no history yet: {folder}")
    unit = f"{UNITS}/calc-mcp-lock"
    if a.unlock:
        subprocess.run(["systemctl", "disable", "--now", "calc-mcp-lock.timer"], check=False)
        for f in (f"{unit}.timer", f"{unit}.service", f"{HOME}/lock_history.py"):
            if os.path.exists(f):
                os.unlink(f)
        subprocess.run(["systemctl", "daemon-reload"], check=False)
        print(unlock(folder, user.pw_uid), "unlocked. The history itself was not touched.")
        return 0
    if not test(user, data):
        sys.exit("The test failed, nothing was installed.")
    os.makedirs(HOME, 0o755, exist_ok=True)
    with open(__file__, "rb") as f, open(f"{HOME}/lock_history.py", "wb") as g:
        g.write(f.read())
    os.chmod(f"{HOME}/lock_history.py", 0o644)
    for ending, text in ((".service", SERVICE), (".timer", TIMER)):
        with open(unit + ending, "w") as f:
            f.write(text.format(user=user.pw_name, folder=folder, home=HOME, uid=user.pw_uid))
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "start", "calc-mcp-lock.service"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "calc-mcp-lock.timer"], check=True)
    print("Done. State: systemctl status calc-mcp-lock.timer")
    return 0


if __name__ == "__main__":
    sys.exit(main())
