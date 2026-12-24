"""contextmanager that survives UNO exceptions.

contextlib assigns exc.__traceback__, which UNO exception objects refuse, so any office error
inside a `with` block would turn into an unrelated RuntimeException.
"""
from __future__ import annotations

import functools


class _Block:
    def __init__(self, gen):
        self.gen = gen

    def __enter__(self):
        return next(self.gen)

    def __exit__(self, kind, value, tb):
        if kind is None:
            for _ in self.gen:
                raise RuntimeError("generator did not stop")
            return False
        try:
            self.gen.throw(value)
        except StopIteration:
            return True
        except BaseException as e:
            if e is value or type(e) is type(value):
                return False
            raise
        raise RuntimeError("generator did not stop")


def block(fn):
    @functools.wraps(fn)
    def make(*args, **kw):
        return _Block(fn(*args, **kw))
    return make
