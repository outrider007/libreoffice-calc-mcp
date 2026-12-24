from __future__ import annotations


class CalcError(Exception):
    """A problem worth explaining to the user. `key` names a text in locales/."""

    def __init__(self, key: str, **args):
        super().__init__(key)
        self.key, self.args_ = key, args

    def __str__(self) -> str:
        from .i18n import t
        return t(self.key, **self.args_)
