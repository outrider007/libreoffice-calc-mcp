"""Connection to the running LibreOffice.

Security: only the local pipe is used, never a network port. Before connecting we check that
the pipe really belongs to the user (system.check_pipe), so another account on the same computer
can neither reach the office nor pretend to be it.

UNO calls block, so they all run in one worker thread. When a call does not return in time,
another thread takes over on the same connection, and the late job is interrupted the moment
the office lets it go.
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import sys
import threading
import time

import uno
import unohelper
from com.sun.star.awt import XCallback
from com.sun.star.beans import PropertyValue
from com.sun.star.lang import XEventListener

from . import config, i18n, system
from .errors import CalcError

log = logging.getLogger("calc_mcp")
TIMEOUT = 20.0


def pv(name, value):
    p = PropertyValue()
    p.Name, p.Value = name, value
    return p


def pipe_name(cfg) -> str:
    return os.environ.get("CALC_MCP_PIPE") or cfg.pipe


def check_pipe(name: str) -> None:
    if not name.replace("_", "").replace("-", "").isalnum():
        raise CalcError("pipe_unsafe", path=name)
    system.check_pipe(name)


class Link:
    """One live connection: component context, desktop and a way to cut it."""

    def __init__(self, pipe: str):
        self.pipe = pipe
        self.step: str | None = None          # the undo step our last change left, see write.take_back
        local = uno.getComponentContext()
        sm = local.ServiceManager
        connector = sm.createInstanceWithContext("com.sun.star.connection.Connector", local)
        factory = sm.createInstanceWithContext("com.sun.star.bridge.BridgeFactory", local)
        end = time.monotonic() + 3
        while True:
            check_pipe(pipe)                 # every time: the office may have ended meanwhile and left the name free
            try:
                connection = connector.connect(f"pipe,name={pipe}")
            except Exception as e:
                raise CalcError("not_running") from e
            self.bridge = factory.createBridge("", "urp", connection, None)
            try:
                self.ctx = self.bridge.getInstance("StarOffice.ComponentContext")
                break
            except Exception:
                # A connection that shares its objects with another one of this process can end during its
                # first call, on a busy Windows several times in a row. When the office itself has gone, the next connect says so.
                if time.monotonic() > end:
                    raise
                log.warning("the connection ended during its first call, trying again")
                time.sleep(0.1)
        if self.ctx is None:
            raise CalcError("not_running")
        self.gone = threading.Event()
        self.bridge.addEventListener(_Gone(self.gone))
        self.desktop = self.create("com.sun.star.frame.Desktop")
        self.later = self.create("com.sun.star.awt.AsyncCallback")

    def _still_there(self):
        """The bridge says it has ended. Believe it only when the office really does not answer: a second
        connection in one process shares the objects of the first and may end by itself, unused."""
        try:
            self.ctx.getServiceManager()
            self.gone.clear()
        except Exception:
            raise CalcError("office_closed") from None

    def answers(self) -> bool:
        """A step can fail with any error when the office ends during it, on Windows for example with "cannot get value"."""
        try:
            return self.ctx.getServiceManager() is not None
        except Exception:
            return False

    def main(self, fn):
        """Run fn in LibreOffice's main thread and return its result.

        Everything that changes the user's workbook or window goes through here. Calls from outside run
        in other threads of the office, and when they repaint (the text cursor, while the user types)
        Qt can crash the whole office (docs/libreoffice-notes.md). The window does not react meanwhile, so keep
        it short. It also means the user cannot do anything between two steps of fn.
        """
        if getattr(_here, "main", False):
            return fn()
        task = _Task(fn, interruptible=False)
        given_up, sent = None, False
        while True:
            try:                             # Abandoned can come at any point here, mostly inside wait()
                if not sent:
                    self.later.addCallback(_MainCall(task), None)
                    sent = True
                while not task.done.wait(0.1):
                    if self.gone.is_set():
                        self._still_there()
                break
            except Abandoned as e:           # wait for it anyway: what comes next must not overtake it
                given_up = e
                task.interrupt()
        if given_up:
            raise given_up
        if task.error is not None:
            raise task.error
        return task.result

    def create(self, service: str, *args):
        sm = self.ctx.ServiceManager
        if args:
            return sm.createInstanceWithArgumentsAndContext(service, args, self.ctx)
        return sm.createInstanceWithContext(service, self.ctx)

    def setting(self, node: str, prop: str):
        provider = self.create("com.sun.star.configuration.ConfigurationProvider")
        access = provider.createInstanceWithArguments(
            "com.sun.star.configuration.ConfigurationAccess", (pv("nodepath", node),))
        return access.getPropertyValue(prop)

    def cut(self):
        try:
            self.bridge.dispose()
        except Exception:
            pass


class Abandoned(BaseException):
    """Raised inside a job that took too long, as soon as the office lets it continue. It then cleans up
    after itself (takes back what it did, writes the result to the history) and changes nothing more."""


def _throw(thread: int, kind):
    """Raise an exception in another thread at its next step, or (None) call off one that has not come yet."""
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread), ctypes.py_object(kind) if kind else None)


def interruptible(fn):
    """Run the part of a main thread task that may be cut off when it takes too long. Around it nothing is: an exception
    that comes from outside could otherwise hit the cleaning up (closing the undo step, taking the change back) and skip it."""
    task = getattr(_here, "task", None)
    if task is None or task.open:
        return fn()
    with task.guard:
        if task.cancelled:
            raise Abandoned
        task.open = True
    try:
        return fn()
    finally:
        with task.guard:
            task.open = False
            if task.cancelled:
                _throw(threading.get_ident(), None)
        if task.cancelled and not isinstance(sys.exception(), Abandoned):
            raise Abandoned


class _Task:
    """A function run in some thread, with its result, that another thread can interrupt."""

    def __init__(self, fn, interruptible: bool = True):
        self.open = interruptible               # may an exception be thrown into it now?
        self.fn, self.done, self.result, self.error = fn, threading.Event(), None, None
        self.thread: int | None = None          # set while fn runs
        self.cancelled = self.claimed = False
        self.guard = threading.RLock()

    def claim(self) -> bool:
        with self.guard:
            first, self.claimed = not self.claimed, True
        return first

    def interrupt(self):
        with self.guard:
            self.cancelled = True
            if self.thread is not None and self.open:
                _throw(self.thread, Abandoned)

    def run(self, *args):
        with self.guard:
            if self.cancelled:                  # the caller has given up before it began
                raise Abandoned
            self.thread = threading.get_ident()
        outer, _here.task = getattr(_here, "task", None), self
        try:
            return self.fn(*args)
        finally:
            _here.task = outer
            with self.guard:
                self.thread = None


_here = threading.local()


class _MainCall(unohelper.Base, XCallback):
    def __init__(self, task: _Task):
        self.task = task

    def notify(self, data):
        task = self.task
        if not task.claim():                      # sent twice, see Link.main
            return
        was = getattr(_here, "main", False)       # a dialog runs its own loop, so calls can nest
        _here.main = True
        try:
            task.result = task.run()
        except BaseException as e:
            task.error = e
        finally:
            _here.main = was
            task.done.set()


class _Gone(unohelper.Base, XEventListener):
    def __init__(self, event: threading.Event):
        self.event = event

    def disposing(self, source):
        self.event.set()


class Office:
    def __init__(self, pipe: str | None = None):
        self._pipe = pipe
        self._lock = threading.Lock()
        self._link: Link | None = None
        self._jobs: queue.Queue | None = None

    def call(self, fn, timeout: float = TIMEOUT):
        """Run fn(link) in the worker thread and wait at most `timeout` seconds for it."""
        job = _Task(fn)
        with self._lock:
            if self._jobs is None:
                self._jobs = queue.Queue()
                threading.Thread(target=self._work, args=(self._jobs,), daemon=True, name="uno").start()
            jobs = self._jobs
            jobs.put(job)
        if not job.done.wait(timeout):
            # The connection stays open and only the thread is replaced. Closing the connection to a living
            # office would leave dead objects behind and this process could never connect again
            # (docs/libreoffice-notes.md); other threads can go on using it even while one waits for a dialog.
            with self._lock:
                if self._jobs is jobs:
                    self._jobs = None
                jobs.put(None)
            job.interrupt()
            raise CalcError("timeout", seconds=int(timeout))
        if job.error is not None:
            raise job.error
        return job.result

    def drain(self, seconds: float = 15.0) -> None:
        """Before exiting: let a change in progress finish, so that no half-done step stays in the workbook."""
        with self._lock:
            jobs = self._jobs
        if jobs is not None:
            last = _Task(lambda link: None)
            jobs.put(last)
            last.done.wait(seconds)

    def _connect(self, jobs) -> Link:
        with self._lock:
            link = self._link
        if link is not None:
            try:
                link.desktop.getName() if hasattr(link.desktop, "getName") else link.desktop.Name
                return link
            except Exception:
                link.cut()
        cfg = config.load()
        link = Link(self._pipe or pipe_name(cfg))
        lang = cfg.language
        if not lang:
            try:
                lang = link.setting("/org.openoffice.Setup/L10N", "ooLocale")
            except Exception:
                lang = None
        i18n.set_language(lang)
        with self._lock:
            if self._jobs is jobs:
                self._link = link
        return link

    def _work(self, jobs):
        while True:
            job = jobs.get()
            if job is None:
                return
            link = None
            try:
                link = self._connect(jobs)
                job.result = job.run(link)
            except Abandoned:
                log.warning("a job that took too long has ended")
                return
            except CalcError as e:
                job.error = e
            except BaseException as e:
                name = type(e).__name__
                if "DisposedException" in name or "bridge" in str(e).lower() or link and not link.answers():
                    log.warning("connection lost", exc_info=True)
                    job.error = CalcError("office_closed")
                else:
                    log.exception("unexpected error")
                    job.error = e
            finally:
                job.done.set()
