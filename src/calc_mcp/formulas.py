"""Which cells does a formula read? Used by the privacy filter, so doubt always means "unknown".

LibreOffice's own dependency queries stop at the sheet border, hence this small reader of the
formula text that the API returns (English names, semicolons, dots after sheet names).
"""
from __future__ import annotations

import dataclasses
import functools
import re

from .errors import CalcError
from .sheets import MAX_COL, MAX_ROW, Area, col_index, from_range_address

SHEET = r"\$?(?:'(?:[^']|'')+'|[^\W\d]\w*)\."
CELL = r"\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}"
END = r"(?![\w.(\[#])"
TOKEN = re.compile(rf"""
    (?P<text>"(?:[^"]|"")*")
  | (?P<outside>'(?:[^']|'')*'\#\$?)
  | (?P<ref>(?P<s1>{SHEET})?(?P<c1>{CELL})(?::(?P<s2>{SHEET})?(?P<c2>{CELL}))?{END})
  | (?P<cols>(?P<s3>{SHEET})?\$?(?P<k1>[A-Za-z]{{1,3}}):\$?(?P<k2>[A-Za-z]{{1,3}}){END})
  | (?P<rows>(?P<s4>{SHEET})?\$?(?P<n1>[1-9]\d{{0,6}}):\$?(?P<n2>[1-9]\d{{0,6}}){END})
  | (?P<func>[^\W\d][\w.]*)\s*\(
  | (?P<num>(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?(?!\w))
  | (?P<error>\#(?:N/A|DIV/0!|NAME\?|NULL!|NUM!|VALUE!))
  | (?P<name>(?:{SHEET})?[^\W\d][\w.]*)(?P<part>\[(?:[^\[\]]|\[[^\[\]]*\])*\])?
  | (?P<op>[-+*/^&=<>();{{}}|%!~\s])
""", re.X)

ANYWHERE = {"INDIRECT", "OFFSET", "DDE", "WEBSERVICE", "MULTIPLE.OPERATIONS", "TABLE", "CELL", "INFO", "MACRO", "CALL"}
WEB = {"WEBSERVICE", "DDE", "RTD"}
# they read the last range in the size of the first one, whatever size is written
STRETCH = {"SUMIF": 1, "AVERAGEIF": 1, "LOOKUP": 2}
GENERATED = {"SEQUENCE", "RANDARRAY", "MUNIT", "EXPAND"}
NUMERIC = {"ROW", "COLUMN", "ROWS", "COLUMNS", "MATCH", "COUNT", "COUNTA", "MAX", "MIN", "SHEET", "SHEETS"}
ADDITIVE = {"SUM", "MIN", "MAX", "AVERAGE", "MEDIAN"}


@dataclasses.dataclass(frozen=True)
class Parsed:
    areas: tuple[Area, ...] = ()
    names: tuple[str, ...] = ()
    unknown: bool = False
    stretch: int = 0             # 1: ranges may be read in the size of the largest one; 2: also turned by 90 degrees
    bare: bool = False           # has a reference without a sheet
    linear: bool = False         # only sums and averages of references: may be shown as a percentage


@functools.lru_cache(maxsize=200_000)
def parse(formula: str, sheet: int, sheets: tuple[str, ...], functions: frozenset[str]) -> Parsed:
    text = formula.strip()
    if text.startswith("{=") and text.endswith("}"):
        text = text[1:-1]
    text = text[1:] if text.startswith("=") else text
    index = {n.lower(): i for i, n in enumerate(sheets)}
    areas, names = [], []
    unknown, linear, pos = False, True, 0
    stretch, bare, generated = 0, False, "{" in text

    def sheet_of(prefix):
        if prefix is None:
            return sheet
        n = prefix[:-1].lstrip("$")
        if n.startswith("'"):
            n = n[1:-1].replace("''", "'")
        return index.get(n.lower())

    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            return Parsed(unknown=True)
        pos = m.end()
        kind = m.lastgroup if m.lastgroup not in ("s1", "c1", "s2", "c2", "part") else None
        if (m["ref"] and not m["s1"]) or (m["cols"] and not m["s3"]) or (m["rows"] and not m["s4"]):
            bare = True
        if m["ref"]:
            a = sheet_of(m["s1"])
            b = sheet_of(m["s2"]) if m["s2"] else a
            if a is None or b is None:
                unknown = True
                continue
            (c0, r0), (c1, r1) = _cell(m["c1"]), _cell(m["c2"] or m["c1"])
            if max(c0, c1) > MAX_COL or max(r0, r1) > MAX_ROW:       # no such cell, so it is a name: YTD2026
                names.append(m["ref"])
                unknown = unknown or bool(m["c2"])
                linear = False
                continue
            for s in range(min(a, b), max(a, b) + 1):
                areas.append(Area(s, min(c0, c1), min(r0, r1), max(c0, c1), max(r0, r1)))
        elif m["cols"]:
            s, k1, k2 = sheet_of(m["s3"]), col_index(m["k1"]), col_index(m["k2"])
            if s is None or max(k1, k2) > MAX_COL:
                unknown = True
            else:
                areas.append(Area(s, min(k1, k2), 0, max(k1, k2), MAX_ROW))
        elif m["rows"]:
            s, n1, n2 = sheet_of(m["s4"]), int(m["n1"]) - 1, int(m["n2"]) - 1
            if s is None:
                unknown = True
            else:
                areas.append(Area(s, 0, min(n1, n2), MAX_COL, max(n1, n2)))
        elif m["func"]:
            f = m["func"].upper()
            if f in ANYWHERE or f not in functions:
                unknown = True
            stretch = max(stretch, STRETCH.get(f, 0))
            generated = generated or f in GENERATED
            if f not in ADDITIVE:
                linear = False
        elif m["name"]:
            names.append(m["name"])
            linear = False
        elif m["outside"]:
            unknown = True
        elif m["op"]:
            if m["op"] not in "+-(); \t\n":
                linear = False
        elif kind != "op":
            linear = False
    unknown = unknown or bool(stretch and generated)
    return Parsed(tuple(areas), tuple(names), unknown, stretch, bare, linear and bool(areas) and not unknown)


def stretched(areas: list[Area], how: int) -> list[Area]:
    if not how or not areas:
        return areas
    rows, cols = max(a.rows for a in areas), max(a.cols for a in areas)
    if how == 2:
        rows = cols = max(rows, cols)
    return [Area(a.sheet, a.c0, a.r0, min(MAX_COL, a.c0 + max(a.cols, cols) - 1), min(MAX_ROW, a.r0 + max(a.rows, rows) - 1))
            for a in areas]


FILES = re.compile(r"'((?:[^']|'')*)'#")


def outside_files(formula: str) -> list[str]:
    """Other documents named anywhere in the formula, also inside a text for INDIRECT."""
    return [m.replace("''", "'") for m in FILES.findall(formula)]


def _tokens(formula: str) -> list | None:
    text, out, pos = formula.strip().removeprefix("{").removeprefix("="), [], 0
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            return None
        out.append(m)
        pos = m.end()
    return out


def check_addresses(formula: str, whole: bool = True) -> None:
    """DDE reads a file past the privacy rules (=DDE("soffice";"/private.ods";"A1")), and on Windows it and RTD can start programs.
    `whole` is for Windows, where a mere look at \\\\server\\x sends a hash of the password there: the place a formula reads must
    stand in it as a text, not be put together or come from a cell."""
    if not outside(formula):
        return
    tokens = _tokens(formula)
    if tokens is None:
        if re.search(r"DDE|RTD", formula, re.I):
            raise CalcError("external_dde")
        if whole:
            raise CalcError("external_computed")
        return
    for i, m in enumerate(tokens):
        f = (m["func"] or "").upper().rsplit(".", 1)[-1]
        first = next((x["text"] or "" for x in tokens[i + 1:] if not (x["op"] or "").isspace()), "")[1:]
        if f in ("DDE", "RTD"):
            raise CalcError("external_dde")
        if not whole:
            continue
        if (f == "WEBSERVICE" and not re.match(r"https?://", first, re.I)) or \
                (f == "INDIRECT" and not _plain_address(tokens[i + 1:]) and not FILES.match(first)):
            raise CalcError("external_computed")


def outside(formula: str) -> bool:
    """May the formula fetch data from the web, other programs or other files? Doubt means yes."""
    tokens = _tokens(formula)
    if tokens is None:
        return bool(re.search(r"WEBSERVICE|DDE|RTD|INDIRECT|#|://|\[", formula, re.I))
    for i, m in enumerate(tokens):
        if m["outside"]:
            return True
        if m["func"]:
            f = m["func"].upper().rsplit(".", 1)[-1]
            if f in WEB or (f == "INDIRECT" and not _plain_address(tokens[i + 1:])):
                return True
    return False


def _plain_address(tokens) -> bool:
    """The argument of INDIRECT is put together only from texts and numbers that cannot name a file."""
    depth, skip = 1, None
    for m in tokens:
        if m["func"]:
            depth += 1
            if skip is None:
                if m["func"].upper() in NUMERIC:
                    skip = depth
                elif m["func"].upper() != "ADDRESS":
                    return False
            continue
        if m["op"] == "(":
            depth += 1
        elif m["op"] == ")":
            if skip == depth:
                skip = None
            depth -= 1
            if depth == 0:
                return True
        elif skip is not None or m["num"] or m["op"]:
            continue
        elif not m["text"] or re.search(r"#|\[|://|file:", m["text"], re.I):
            return False
    return False


def _cell(text: str) -> tuple[int, int]:
    m = re.match(r"\$?([A-Za-z]+)\$?(\d+)", text)
    return col_index(m[1]), int(m[2]) - 1


_functions: frozenset[str] | None = None


def function_names(link_or_create) -> frozenset[str]:
    """Names of LibreOffice's built-in functions. Anything else (a macro) can read any cell."""
    global _functions
    if _functions is None:
        mapper = link_or_create("com.sun.star.sheet.FormulaOpCodeMapper")
        _functions = frozenset(x.Name.upper() for group in (0, 2147483647) for x in mapper.getAvailableMappings(1, group))
    return _functions


class Names:
    """Named ranges, named expressions and tables, turned into the areas they stand for."""

    def __init__(self, doc, functions):
        self.doc, self.functions, self.sheets = doc, functions, doc.Sheets.ElementNames
        self.tables = {}
        for n in doc.DatabaseRanges.ElementNames:
            self.tables[n.lower()] = from_range_address(doc.DatabaseRanges.getByName(n).DataArea)
        self.content: dict[str, list[tuple[int, str]]] = {}
        scopes = [(0, doc.NamedRanges)] + [(i, doc.Sheets.getByIndex(i).NamedRanges) for i in range(doc.Sheets.Count)]
        for i, scope in scopes:
            for n in scope.ElementNames:
                self.content.setdefault(n.lower(), []).append((i, scope.getByName(n).Content))
        self._done: dict[str, tuple[tuple[Area, ...], bool]] = {}

    def areas(self, name: str, depth: int = 0) -> tuple[tuple[Area, ...], bool]:
        """(areas, unknown)"""
        key = name.rsplit(".", 1)[-1].lower() if name.lower() not in self.content else name.lower()
        if key in self._done:
            return self._done[key]
        found, unknown = [self.tables[key]] if key in self.tables else [], False
        if key not in self.content and found:
            return tuple(found), False
        if key not in self.content or depth > 8:
            return (), True
        for sheet, content in self.content[key]:
            p = parse("=" + content, sheet, self.sheets, self.functions)
            relative = re.search(rf"(?<![\w$])[A-Za-z]{{1,3}}\$?\d|\$[A-Za-z]{{1,3}}\d", re.sub(r'"[^"]*"', "", content))
            unknown = unknown or p.unknown or p.bare or bool(p.stretch) or bool(relative)
            found += p.areas
            for n in p.names:
                a, u = self.areas(n, depth + 1)
                found += a
                unknown = unknown or u
        self._done[key] = (tuple(found), unknown)
        return self._done[key]


def all_formulas(doc) -> list[tuple[int, int, int, str]]:
    """(sheet, column, row, formula) of every formula cell in the workbook."""
    out = []
    for i in range(doc.Sheets.Count):
        sheet = doc.Sheets.getByIndex(i)
        for ra in sheet.queryContentCells(16).RangeAddresses:
            block = sheet.getCellRangeByPosition(ra.StartColumn, ra.StartRow, ra.EndColumn, ra.EndRow).getFormulaArray()
            for r, line in enumerate(block):
                for c, f in enumerate(line):
                    out.append((i, ra.StartColumn + c, ra.StartRow + r, f))
    return out
