"""Isolated LibreOffice for tests: own profile, own pipe, own virtual screen and D-Bus.

It never touches the user's profile, their pipe (claude_calc) or their desktop.

    python tests/sandbox.py PIPE DIR     # runs until killed
"""
from __future__ import annotations

import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Setup/Office"><prop oor:name="ooSetupConnectionURL" oor:op="fuse"><value>pipe,name={pipe};urp;</value></prop></item>
<item oor:path="/org.openoffice.Setup/L10N"><prop oor:name="ooLocale" oor:op="fuse"><value>{ui}</value></prop><prop oor:name="ooSetupSystemLocale" oor:op="fuse"><value>cs-CZ</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse"><value>false</value></prop><prop oor:name="ShowTipOfTheDay" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Setup/Product"><prop oor:name="ooSetupLastVersion" oor:op="fuse"><value>99.9</value></prop><prop oor:name="LastTimeDonateShown" oor:op="fuse"><value>4102444800</value></prop><prop oor:name="LastTimeGetInvolvedShown" oor:op="fuse"><value>4102444800</value></prop></item>
</oor:items>
"""


class Sandbox:
    def __init__(self, pipe: str, root: str | None = None, ui: str = "cs", height: int = 800):
        assert pipe != "claude_calc", "that is the user's real pipe"
        self.pipe = pipe
        self.root = pathlib.Path(root or tempfile.mkdtemp(prefix="calcmcp-"))
        self.ui, self.height = ui, height
        self.proc: subprocess.Popen | None = None

    def start(self, *files: str) -> "Sandbox":
        user = self.root / "profile" / "user"
        if not user.exists():
            user.mkdir(parents=True)
            (user / "registrymodifications.xcu").write_text(XCU.format(pipe=self.pipe, ui=self.ui))
        run = self.root / "run"
        run.mkdir(exist_ok=True)
        run.chmod(0o700)
        (self.root / "cfg").mkdir(exist_ok=True)
        env = dict(os.environ, XDG_RUNTIME_DIR=str(run), XDG_CONFIG_HOME=str(self.root / "cfg"),
                   XDG_CACHE_HOME=str(self.root / "cache"), QT_QPA_PLATFORM="wayland", SAL_USE_VCLPLUGIN="kf6")
        for k in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(k, None)
        office = ["/usr/lib/libreoffice/program/soffice", f"-env:UserInstallation=file://{self.root}/profile",
                  "--norestore", "--nologo", "--calc", *files]
        inner = self.root / "start.sh"
        inner.write_text("#!/bin/sh\nexport XDG_CURRENT_DESKTOP=KDE\nexec " + " ".join(f"'{a}'" for a in office) + "\n")
        inner.chmod(0o755)
        bus = self.root / "bus.conf"            # a private bus with no services to start
        bus.write_text('<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" '
                       '"http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd"><busconfig><type>session</type>'
                       f'<listen>unix:dir={run}</listen><auth>EXTERNAL</auth><policy context="default">'
                       '<allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/>'
                       '</policy></busconfig>')
        log = open(self.root / "log", "ab")
        kwin_env = dict(env)
        kwin_env.pop("QT_QPA_PLATFORM")
        kwin_env["KWIN_WAYLAND_NO_PERMISSION_CHECKS"] = "1"  # lets tests/keys.py type here
        self.proc = subprocess.Popen(
            ["dbus-run-session", f"--config-file={bus}", "--", "kwin_wayland", "--virtual", "--width", "1280", "--height", str(self.height),
             "--no-lockscreen", "--no-global-shortcuts", "--socket", "wl-test", str(inner)],
            env=kwin_env, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        return self

    def wait(self, timeout: float = 40):
        """Return (ctx, desktop) once the office answers."""
        import uno
        end = time.time() + timeout
        while True:
            try:
                local = uno.getComponentContext()
                r = local.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", local)
                ctx = r.resolve(f"uno:pipe,name={self.pipe};urp;StarOffice.ComponentContext")
                return ctx, ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
            except Exception:
                if time.time() > end:
                    raise
                time.sleep(0.2)

    def stop(self, remove: bool = True):
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(8)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
        if remove:
            shutil.rmtree(self.root, ignore_errors=True)


if __name__ == "__main__":
    s = Sandbox(sys.argv[1], sys.argv[2]).start(*sys.argv[3:])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        s.proc.wait()
    finally:
        s.stop(remove=False)
