"""~/.config/calc-mcp/config.toml. Only the user edits it; no tool ever writes it.

Keys work in English and in Czech. An unknown key is an error on purpose: a typo in a
privacy rule must not silently leave something visible.
"""
from __future__ import annotations

import dataclasses
import os
import pathlib
import tomllib

from . import system
from .errors import CalcError
from .i18n import t

ALIASES = {
    "jazyk": "language", "slozky": "folders", "roura": "pipe", "makra": "macros",
    "makra_bez_dotazu": "macros_without_asking",
    "historie_mez_mb": "history_limit_mb", "soukromi": "privacy",
    "sesit": "workbook", "skryte": "hidden", "procenta": "percent", "povolit_zapis": "allow_write",
    "bunky": "cells", "zaklad": "base",
}


@dataclasses.dataclass
class Percent:
    cells: str
    base: str | float
    allow_write: bool = False


@dataclasses.dataclass
class PrivacyRule:
    workbook: str
    hidden: list[str] = dataclasses.field(default_factory=list)
    percent: list[Percent] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Config:
    language: str | None = None
    folders: list[str] = dataclasses.field(default_factory=list)
    pipe: str = "claude_calc"
    macros: bool = False
    macros_without_asking: bool = False          # leave the question to the Claude app
    history_limit_mb: int = 2000
    privacy: list[PrivacyRule] = dataclasses.field(default_factory=list)

    def folder_paths(self) -> list[pathlib.Path]:
        return [pathlib.Path(f).expanduser().resolve() for f in self.folders]


def path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CALC_MCP_CONFIG") or system.config_dir() / "config.toml").expanduser()


def data_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CALC_MCP_DATA") or system.data_dir()).expanduser()


def _build(cls, raw, where: str):
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected a table")
    fields = {f.name: f for f in dataclasses.fields(cls)}
    out = {}
    for key, value in raw.items():
        name = ALIASES.get(key, key)
        if name not in fields or name in out:
            raise ValueError(f"{where}: unknown or repeated key '{key}'")
        out[name] = value
    return out


def _strings(value, where: str) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{where}: expected a list of texts")
    return value


def parse(text: str) -> Config:
    top = _build(Config, tomllib.loads(text), "config")
    for key, kind in (("language", str), ("pipe", str), ("macros", bool), ("macros_without_asking", bool), ("history_limit_mb", int)):
        if key in top and type(top[key]) is not kind:
            raise ValueError(f"{key}: expected {kind.__name__}")
    if "folders" in top:
        top["folders"] = _strings(top["folders"], "folders")
    rules = []
    raw_rules = top.get("privacy", [])
    if not isinstance(raw_rules, list):
        raise ValueError("privacy: write it as [[privacy]]")
    for i, raw in enumerate(raw_rules, 1):
        r = _build(PrivacyRule, raw, f"privacy {i}")
        if not isinstance(r.get("workbook"), str) or not r["workbook"].strip():
            raise ValueError(f"privacy {i}: 'workbook' is missing")
        r["hidden"] = _strings(r.get("hidden", []), f"privacy {i} hidden") if r.get("hidden") else []
        percents = []
        raw_percent = r.get("percent", [])
        for raw_p in raw_percent if isinstance(raw_percent, list) else [raw_percent]:
            p = _build(Percent, raw_p, f"privacy {i} percent")
            if not isinstance(p.get("cells"), str):
                raise ValueError(f"privacy {i} percent: 'cells' is missing")
            base = p.get("base")
            if isinstance(base, bool) or not isinstance(base, (str, int, float)):
                raise ValueError(f"privacy {i} percent: 'base' is missing")
            if type(p.get("allow_write", False)) is not bool:
                raise ValueError(f"privacy {i} percent: 'allow_write' must be true or false")
            percents.append(Percent(**p))
        r["percent"] = percents
        if not r["hidden"] and not percents:
            raise ValueError(f"privacy {i}: the rule hides nothing")
        rules.append(PrivacyRule(**r))
    top["privacy"] = rules
    # a rule with a path that lost a backslash would protect nothing
    if system.WINDOWS and any(c < " " for p in [*top.get("folders", []), *(r.workbook for r in rules)] for c in p):
        raise ValueError("a control character in a path: \"C:\\new\" holds a line break, write 'C:\\new' or C:/new")
    return Config(**top)


def load() -> Config:
    p = path()
    try:
        text = p.read_text("utf-8")
    except FileNotFoundError:
        return Config()
    except OSError as e:
        raise CalcError("config_bad", path=str(p), why=str(e))
    try:
        return parse(text)
    except (ValueError, TypeError) as e:
        hint = " " + t("config_backslash") if system.WINDOWS and "\\" in text else ""
        raise CalcError("config_bad", path=str(p), why=str(e) + hint)
