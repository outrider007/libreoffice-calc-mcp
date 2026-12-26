"""Real key presses inside the sandbox's virtual screen, through KWin's fake-input protocol.

Minimal Wayland client, no dependencies. Works only against the sandbox compositor, which
runs with permission checks off; it cannot type into the user's desktop.
"""
from __future__ import annotations

import os
import socket
import struct
import sys
import time

KEY = {"\n": 28, "\x1b": 1, " ": 57, "\t": 15, "=": 13, "-": 12, ",": 51, ".": 52, ";": 39, "/": 53,
       "<left>": 105, "<right>": 106, "<up>": 103, "<down>": 108, "<ctrl>": 29, "<shift>": 42, "<del>": 111, "<f2>": 60}
KEY.update({str(n): (11 if n == 0 else n + 1) for n in range(10)})
for row, start in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    KEY.update({ch: start + i for i, ch in enumerate(row)})


class Keys:
    def __init__(self, socket_path: str):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(5)
        self.s.connect(socket_path)
        self._send(1, 1, struct.pack("=I", 2))        # wl_display.get_registry -> 2
        self._send(1, 0, struct.pack("=I", 3))        # wl_display.sync -> 3
        found, buf = None, b""
        done = False
        while not done:
            buf += self.s.recv(65536)
            while len(buf) >= 8:
                obj, head = struct.unpack("=II", buf[:8])
                size, op = head >> 16, head & 0xFFFF
                if len(buf) < size:
                    break
                body, buf = buf[8:size], buf[size:]
                if obj == 2 and op == 0:
                    name, n = struct.unpack("=II", body[:8])
                    iface = body[8:8 + n - 1].decode()
                    if iface == "org_kde_kwin_fake_input":
                        found = (name, struct.unpack("=I", body[-4:])[0])
                elif obj == 3:
                    done = True
        if not found:
            raise RuntimeError("compositor does not offer fake input")
        self._send(2, 0, struct.pack("=I", found[0]) + self._str("org_kde_kwin_fake_input")
                   + struct.pack("=II", min(found[1], 4), 4))
        self._send(4, 0, self._str("calc-mcp tests") + self._str("simulated typing"))

    @staticmethod
    def _str(text: str) -> bytes:
        raw = text.encode() + b"\0"
        return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)

    def _send(self, obj: int, op: int, body: bytes = b""):
        self.s.sendall(struct.pack("=II", obj, (len(body) + 8) << 16 | op) + body)

    def key(self, code: int, down: bool):
        self._send(4, 10, struct.pack("=II", code, int(down)))

    def click(self, x: int, y: int):
        self._send(4, 9, struct.pack("=ii", x * 256, y * 256))
        time.sleep(0.05)
        for state in (1, 0):
            self._send(4, 2, struct.pack("=II", 0x110, state))
            time.sleep(0.03)

    def type(self, *parts: str, delay: float = 0.01):
        """Strings are typed letter by letter; '<ctrl>+z' style parts are chords."""
        for part in parts:
            if part.startswith("<") and "+" in part:
                codes = [KEY[k] for k in part.split("+")]
            elif part.startswith("<"):
                codes = [KEY[part]]
            else:
                for ch in part:
                    self.key(KEY[ch], True)
                    self.key(KEY[ch], False)
                    time.sleep(delay)
                continue
            for c in codes:
                self.key(c, True)
            for c in reversed(codes):
                self.key(c, False)
            time.sleep(delay)


# ---------------------------------------------------------------- Windows

VK = {"\n": 0x0D, "\x1b": 0x1B, " ": 0x20, "\t": 0x09, "<left>": 0x25, "<up>": 0x26, "<right>": 0x27, "<down>": 0x28,
      "<ctrl>": 0x11, "<shift>": 0x10, "<del>": 0x2E, "<f2>": 0x71}


class DesktopKeys:
    """The same for the desktop of a Windows test machine, whatever its keyboard layout is."""

    def __init__(self, _=None):
        assert os.environ.get("CALC_MCP_TEST_DESKTOP") == "1", "the tests would type into this desktop"
        import win32api
        self.api = win32api

    def _press(self, code: int, up: bool):
        self.api.keybd_event(code, self.api.MapVirtualKey(code, 0), (2 if up else 0) | (1 if 0x25 <= code <= 0x2E else 0), 0)

    def _letter(self, ch: str):
        """A character as such; key codes would depend on the layout."""
        import ctypes
        for flags in (4, 6):
            # INPUT: type, padding, then KEYBDINPUT (vk, scan, flags, time, padding, extra) and the rest of the union
            raw = struct.pack("=IIHHIIIQQ", 1, 0, 0, ord(ch), flags, 0, 0, 0, 0)
            assert len(raw) == 40
            buf = ctypes.create_string_buffer(raw, 40)
            assert ctypes.windll.user32.SendInput(1, buf, 40) == 1, "SendInput was refused"

    def bring_forward(self, window: int):
        """Windows lets a program put a window in front only while the keyboard is its own, so the threads are joined for a moment."""
        import win32gui
        import win32process
        me = self.api.GetCurrentThreadId()
        for _ in range(40):
            front = win32gui.GetForegroundWindow()
            if front == window:
                return
            other = win32process.GetWindowThreadProcessId(front)[0] if front else 0
            self.api.keybd_event(0x12, 0, 2, 0)              # Alt released: counts as input from here and opens no menu
            try:
                if other and other != me:
                    win32process.AttachThreadInput(me, other, True)
                win32gui.SetForegroundWindow(window)
            except win32gui.error:
                pass
            finally:
                if other and other != me:
                    try:
                        win32process.AttachThreadInput(me, other, False)
                    except win32gui.error:
                        pass
            time.sleep(0.05)
        raise RuntimeError(f"the window did not come forward, in front is {win32gui.GetWindowText(win32gui.GetForegroundWindow())!r}")

    def click(self, x: int, y: int):
        self.api.SetCursorPos((x, y))
        time.sleep(0.05)
        for flag in (2, 4):
            self.api.mouse_event(flag, 0, 0, 0, 0)
            time.sleep(0.03)

    def type(self, *parts: str, delay: float = 0.01):
        for part in parts:
            if part.startswith("<"):
                codes = [VK.get(k) or ord(k.upper()) for k in part.split("+")]
                for c in codes:
                    self._press(c, False)
                for c in reversed(codes):
                    self._press(c, True)
                time.sleep(delay)
                continue
            for ch in part:
                if ch in VK:
                    self._press(VK[ch], False)
                    self._press(VK[ch], True)
                else:
                    self._letter(ch)
                time.sleep(delay)


if sys.platform == "win32":
    Keys = DesktopKeys  # noqa: F811
