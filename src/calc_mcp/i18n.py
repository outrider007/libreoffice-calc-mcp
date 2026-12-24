"""User-visible texts in Czech and English. Everything else in the code is English."""
from __future__ import annotations

import json
import os
import pathlib

_DIR = pathlib.Path(__file__).parent / "locales"
_TEXTS = {p.stem: json.loads(p.read_text("utf-8")) for p in _DIR.glob("*.json")}
_lang = "cs" if os.environ.get("LC_ALL", os.environ.get("LANG", "")).startswith("cs") else "en"


def set_language(lang: str | None) -> None:
    global _lang
    if lang:
        _lang = "cs" if lang.lower().startswith("cs") else "en"


def language() -> str:
    return _lang


def t(key: str, **args) -> str:
    text = _TEXTS[_lang].get(key) or _TEXTS["en"].get(key) or key
    return text.format(**args) if args else text
