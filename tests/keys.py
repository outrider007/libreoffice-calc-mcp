"""Real key presses inside the sandbox's virtual screen, through KWin's fake-input protocol.

Minimal Wayland client, no dependencies. Works only against the sandbox compositor, which
runs with permission checks off; it cannot type into the user's desktop.
"""
from __future__ import annotations

import socket
import struct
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
