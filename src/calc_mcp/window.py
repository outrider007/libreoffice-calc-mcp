"""The question window on Windows, a program of its own (stdin: the question as JSON, stdout: no, once, always or timeout).

A process of its own can be ended when it hangs, and it does not hold the server. Imports nothing from calc_mcp."""
import ctypes
import json
import sys
import time
from ctypes import wintypes as W

DENY, ALLOW = 100, 101
CREATED, CLICKED, TIMER = 0, 2, 4                # notifications of the task dialog
CLICK = 0x400 + 102                              # TDM_CLICK_BUTTON
CAN_CANCEL, WITH_TIMER = 0x8, 0x800
WARNING = 0xFFFF
Callback = ctypes.WINFUNCTYPE(ctypes.c_long, W.HWND, W.UINT, W.WPARAM, W.LPARAM, ctypes.c_ssize_t)


class Context(ctypes.Structure):
    _fields_ = [("size", W.ULONG), ("flags", W.DWORD), ("source", W.LPCWSTR), ("arch", W.USHORT), ("lang", W.USHORT),
                ("folder", W.LPCWSTR), ("resource", ctypes.c_void_p), ("application", W.LPCWSTR), ("module", W.HMODULE)]


class Button(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("id", ctypes.c_int), ("text", W.LPCWSTR)]


class Dialog(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("size", W.UINT), ("parent", W.HWND), ("instance", W.HINSTANCE), ("flags", W.DWORD), ("common", W.DWORD),
                ("title", W.LPCWSTR), ("icon", ctypes.c_void_p), ("heading", W.LPCWSTR), ("text", W.LPCWSTR),
                ("count", W.UINT), ("buttons", ctypes.POINTER(Button)), ("default", ctypes.c_int),
                ("radio_count", W.UINT), ("radios", ctypes.c_void_p), ("radio_default", ctypes.c_int),
                ("tick", W.LPCWSTR), ("more", W.LPCWSTR), ("more_open", W.LPCWSTR), ("more_closed", W.LPCWSTR),
                ("footer_icon", ctypes.c_void_p), ("footer", W.LPCWSTR), ("callback", Callback), ("data", ctypes.c_ssize_t), ("width", W.UINT)]


def _new_controls():
    """The task dialog is only in the newer comctl32, which a program without a manifest gets through the one inside shell32."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateActCtxW.restype = W.HANDLE
    system = ctypes.create_unicode_buffer(260)
    k.GetSystemDirectoryW(system, 260)
    a = Context(size=ctypes.sizeof(Context), flags=8, source=system.value + "\\shell32.dll", resource=124)
    h, cookie = k.CreateActCtxW(ctypes.byref(a)), ctypes.c_size_t()
    if h == W.HANDLE(-1).value or not k.ActivateActCtx(W.HANDLE(h), ctypes.byref(cookie)):
        raise ctypes.WinError(ctypes.get_last_error())
    return ctypes.WinDLL("comctl32")


def show(title: str, text: str, deny: str, allow: str, tick: str | None, seconds: float, reading: float) -> str:
    user = ctypes.WinDLL("user32")
    user.SetProcessDPIAware()
    controls = _new_controls()
    start, late = time.monotonic(), False

    def notify(hwnd, what, wp, lp, data):
        nonlocal late
        if what == CREATED:                       # above the other windows; the keyboard stays where Windows leaves it
            user.SetWindowPos(W.HWND(hwnd), W.HWND(-1), 0, 0, 0, 0, 0x13)
        elif what == TIMER and not late and time.monotonic() - start > seconds:
            late = True
            user.PostMessageW(W.HWND(hwnd), CLICK, DENY, 0)
        elif what == CLICKED and wp == ALLOW and time.monotonic() - start < reading:
            return 1                              # sooner than anyone can read the question: the window stays
        return 0

    buttons, keep = (Button * 2)(Button(DENY, deny), Button(ALLOW, allow)), Callback(notify)
    # Enter and the space bar press the default button and Esc cancels, so all of them refuse
    d = Dialog(size=ctypes.sizeof(Dialog), flags=CAN_CANCEL | WITH_TIMER, title=title, icon=WARNING, text=text, count=2,
               buttons=buttons, default=DENY, tick=tick, callback=keep)
    pressed, ticked = ctypes.c_int(), W.BOOL()
    code = controls.TaskDialogIndirect(ctypes.byref(d), ctypes.byref(pressed), None, ctypes.byref(ticked))
    if code:
        raise OSError(f"TaskDialogIndirect: {code & 0xFFFFFFFF:#x}")
    if late:
        return "timeout"
    return "no" if pressed.value != ALLOW else "always" if ticked.value else "once"


if __name__ == "__main__":
    print(show(**json.loads(sys.stdin.buffer.read())))
