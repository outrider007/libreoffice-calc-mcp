"""What Claude must not see. Every output that holds cell contents passes through a Shield.

Rules come from the user's config.toml. Protected are:
  hidden    cells or whole sheets: nothing is shown
  percent   amounts shown only as a percentage of a base (the account); the base itself is hidden
  derived   any cell whose formula reads a protected one, however indirectly. Otherwise writing
            "=B1" next to a hidden B1 would show it. Shown as a percentage when the formula
            only adds and averages percent cells, hidden otherwise.

When in doubt, hide: a rule that matches nothing, an unreadable formula, an unknown function.
"""
from __future__ import annotations

import bisect
import dataclasses
import fnmatch
import os
import re
import unicodedata

from . import cells, config, formulas, places, system
from .errors import CalcError
from .i18n import t
from .sheets import (MAX_COL, MAX_ROW, Area, area_name, doc_name, doc_path, from_range_address, get_range,
                     parse_plain, resolve, split_sheet, used_area)

HIDDEN = cells.HIDDEN
# formulas whose result can fill more cells than their own: array functions, or a bare range such as =A1:B3
SPILLS = re.compile(r"\b(FILTER|SORT|SORTBY|UNIQUE|SEQUENCE|TOCOL|TOROW|WRAPCOLS|WRAPROWS|VSTACK|HSTACK|TAKE|DROP|EXPAND|"
                    r"CHOOSECOLS|CHOOSEROWS|TRANSPOSE|LET|XLOOKUP|INDEX|TEXTSPLIT|MMULT|IF|FREQUENCY|LINEST|LOGEST|TREND|GROWTH)"
                    r"\s*\(|^=[^(]*:[^(]*$", re.I)


def _fold(s: str) -> str:
    return unicodedata.normalize("NFC", s).casefold()


def rule_matches(rule: config.PrivacyRule, *names: str | None) -> bool:
    patterns = [_fold(p) for p in system.patterns(rule.workbook)]
    forms = [_fold(f) for n in names if n for f in system.forms(n)]
    for n in filter(None, names):
        if (more := system.under(n, rule.workbook)) is None:            # doubt means private
            return True
        forms += map(_fold, more)
    return any(f == p or fnmatch.fnmatchcase(f, p) for f in forms for p in patterns)


def private_file(url: str, doc=None, mine: bool = False) -> bool:
    """Is another document, named in a formula, one that Claude must not read? A rule covers it, or it
    is our own history (full of real values). On Windows a file on another computer raises, unless the folder is allowed
    or the workbook has had the link before (`mine`)."""
    files = system.named_files(url, os.path.dirname((doc and doc_path(doc)) or ""), places.anywhere if mine else places.reachable)
    own = [os.path.realpath(config.data_dir()), os.path.realpath(config.path().parent)]
    return files is None or any(any(system.within(f, d) for d in own) or protected_name(config.load(), os.path.basename(f), f) for f in files)


def protected_name(cfg: config.Config, name: str, path: str | None = None) -> bool:
    return any(rule_matches(r, name, path) for r in cfg.privacy)


@dataclasses.dataclass
class _Percent:
    area: Area
    heading: Area | None
    base: float | None
    base_area: Area | None
    allow_write: bool


def _inside(a: Area, b: Area) -> bool:
    return a.sheet == b.sheet and b.c0 <= a.c0 and a.c1 <= b.c1 and b.r0 <= a.r0 and a.r1 <= b.r1


def _runs(rows: set[int]):
    """{1, 2, 3, 7} -> (1, 3), (7, 7)"""
    start = last = None
    for r in sorted(rows):
        if last is not None and r == last + 1:
            last = r
            continue
        if last is not None:
            yield start, last
        start = last = r
    if last is not None:
        yield start, last


class _Cells:
    """A set of cells with a quick 'is any of them inside this area' question."""

    def __init__(self):
        self.columns: dict[tuple[int, int], list[int]] = {}

    def add(self, s, c, r) -> bool:
        rows = self.columns.setdefault((s, c), [])
        i = bisect.bisect_left(rows, r)
        if i < len(rows) and rows[i] == r:
            return False
        rows.insert(i, r)
        return True

    def has(self, s, c, r) -> bool:
        rows = self.columns.get((s, c), ())
        i = bisect.bisect_left(rows, r)
        return i < len(rows) and rows[i] == r

    def touches(self, a: Area) -> bool:
        wide = a.c1 - a.c0 + 1 > len(self.columns)
        cols = [k for k in self.columns if k[0] == a.sheet and a.c0 <= k[1] <= a.c1] if wide else \
            [(a.sheet, c) for c in range(a.c0, a.c1 + 1) if (a.sheet, c) in self.columns]
        for k in cols:
            rows = self.columns[k]
            i = bisect.bisect_left(rows, a.r0)
            if i < len(rows) and rows[i] <= a.r1:
                return True
        return False

    def each(self):
        for (s, c), rows in self.columns.items():
            for r in rows:
                yield s, c, r


class Shield:
    """Without rules for the workbook this does nothing and costs nothing."""

    def __init__(self, doc, rules: list[config.PrivacyRule], create=None):
        self.doc, self.rules, self.create = doc, rules, create
        self.active = bool(rules)
        self.hidden: list[Area] = []
        self.percent: list[_Percent] = []
        self.sheets_hidden: set[int] = set()
        self.pinned: set[int] = set()           # sheets with rules tied to an address: rows there must not move
        self.fixed: list[Area] = []             # headings the rules are found by
        self.anchors: list[Area] = []           # what each rule really hangs on: a heading, a name, an address
        self.lookalikes: list[int] = []         # how many cells could be mistaken for each heading
        self.inputs: list[Area] = []            # what the bases are computed from, hidden as well
        self.exposed = _Cells()                 # percent cells computed from visible ones: the percentage would give the base away
        self.names: set[str] = set()            # named ranges and tables the rules are found by
        self.pivots: list[Area] = []
        self.derived = _Cells()
        self.derived_percent: dict[tuple[int, int, int], int] = {}
        self.feeds: list[Area] = []             # everything the bases are computed from
        self.feeds_unknown = False
        if self.active:
            self._read_rules()
            self._follow_formulas()

    def renew(self) -> "Shield":
        """After a change: formulas may now read something they did not read before."""
        return Shield(self.doc, self.rules, self.create) if self.active else self

    # ------------------------------------------------------------ rules -> areas

    def _place(self, spec: str) -> tuple[Area, Area | None]:
        doc = self.doc
        try:
            m = re.match(r"(.+)\[([^\[\]]+)\]$", spec.strip())
            if m:
                a = resolve(doc, spec, self._typed)
                owner = m[1].strip()
                if doc.DatabaseRanges.hasByName(owner) or doc.NamedRanges.hasByName(owner):
                    self.names.add(owner)
                    top = from_range_address(doc.DatabaseRanges.getByName(owner).DataArea).r0 \
                        if doc.DatabaseRanges.hasByName(owner) else a.r0 - 1
                else:
                    top = a.r0 - 1
                # to the bottom of the sheet: rows added below must not slip out of the rule
                area = Area(a.sheet, a.c0, top + 1, a.c1, MAX_ROW)
                heading = Area(a.sheet, a.c0, top, a.c1, top)
                self.fixed.append(heading)
                self.anchors.append(heading)
                self.lookalikes.append(self._count(a.sheet, m[2].strip()))
                return area, heading
            sheet, rest = split_sheet(spec)
            if sheet is None:
                if parse_plain(spec.strip(), 0) and not doc.NamedRanges.hasByName(spec.strip()):
                    raise CalcError("privacy_needs_sheet", spec=spec)
                name = spec.strip().strip("'")
                if name in doc.Sheets.ElementNames:
                    i = doc.Sheets.ElementNames.index(name)
                    self.sheets_hidden.add(i)
                    return Area(i, 0, 0, MAX_COL, MAX_ROW), None
                a = resolve(doc, spec, None)
                self.anchors.append(a)
                self.names.add(spec.strip())
                return a, None
            a = resolve(doc, spec, None)
            self.pinned.add(a.sheet)
            self.anchors.append(a)
            return a, None
        except CalcError as e:
            if e.key == "privacy_needs_sheet":
                raise
            raise CalcError("privacy_no_match", spec=spec, workbook=doc_name(doc)) from None

    def _typed(self, s: int, c: int, r: int) -> bool:
        """Only typed text is a heading. A formula could turn into one, depending on a private value."""
        return self.doc.Sheets.getByIndex(s).getCellByPosition(c, r).Type.value != "FORMULA"

    def _count(self, sheet: int, heading: str) -> int:
        u = used_area(self.doc, sheet)
        rng = get_range(self.doc, Area(sheet, u.c0, 0, u.c1, 20))
        return sum(str(v).strip() == heading and (f == v or not f.startswith("="))
                   for vs, fs in zip(rng.getDataArray(), rng.getFormulaArray()) for v, f in zip(vs, fs))

    def _read_rules(self):
        for rule in self.rules:
            for spec in rule.hidden:
                self.hidden.append(self._place(spec)[0])
            for p in rule.percent:
                area, heading = self._place(p.cells)
                base, base_area = None, None
                if isinstance(p.base, str):
                    base_area = self._place(p.base)[0]
                    self.hidden.append(base_area)
                else:
                    base = float(p.base)
                self.percent.append(_Percent(area, heading, base, base_area, p.allow_write))

    # ------------------------------------------------------------ formulas

    def _follow_formulas(self):
        doc = self.doc
        functions = formulas.function_names(self.create)
        names = formulas.Names(doc, functions)
        sheet_names = doc.Sheets.ElementNames
        protected = self.hidden + [p.area for p in self.percent]
        todo = []                     # (cells it fills, areas it reads, parsed)
        for s, c, r, f in formulas.all_formulas(doc):
            p = formulas.parse(f, s, sheet_names, functions)
            reads, unknown = list(p.areas), p.unknown
            for n in p.names:
                a, u = names.areas(n)
                reads += a
                unknown = unknown or u
            reads = formulas.stretched(reads, p.stretch)
            todo.append(((s, c, r), reads, unknown, p.linear, f))
        reads_of = {cell: (reads, unknown) for cell, reads, unknown, _, _ in todo}

        # what the bases are made of
        queue = [p.base_area for p in self.percent if p.base_area]
        seen: set[tuple[int, int, int]] = set()
        self.feeds += queue
        while queue:
            a = queue.pop()
            for cell, (reads, unknown) in reads_of.items():
                if cell not in seen and cell[0] == a.sheet and a.has(cell[1], cell[2]) \
                        and not any(p.area.sheet == cell[0] and p.area.has(cell[1], cell[2]) for p in self.percent):
                    seen.add(cell)
                    self.feeds_unknown = self.feeds_unknown or unknown
                    self.feeds += reads
                    queue += reads

        self.inputs = [a for a in self.feeds if not any(_inside(a, h) for h in protected)]
        direct = protected + self.inputs

        # what reads something protected, directly or not
        pivots = self._pivot_tables()
        used = [used_area(doc, i) for i in range(len(sheet_names))]
        changed = True
        while changed:
            changed = False
            for output, source in pivots:
                if output not in self.pivots and (source is None or self._reads(source, direct)):
                    self.pivots.append(output)
                    direct = direct + [output]
                    changed = True
            rest = []
            for item in todo:
                cell, reads, unknown, linear, f = item
                if not unknown and not any(self._reads(a, direct) for a in reads):
                    rest.append(item)
                    continue
                changed = True
                self.derived.add(*cell)
                if linear and not unknown:
                    k = self._percent_of(reads)
                    if k is not None:
                        self.derived_percent[cell] = k
                # results may spill over the neighbouring cells
                rows = max((min(a.r1, used[a.sheet].r1) - a.r0 + 1 for a in reads), default=1)
                cols = max((min(a.c1, used[a.sheet].c1) - a.c0 + 1 for a in reads), default=1)
                if (rows > 1 or cols > 1) and not linear and SPILLS.search(f):
                    self._spill(cell, rows, cols, reads_of, used[cell[0]])
            todo = rest
        self._find_exposed(reads_of, direct)

    def _find_exposed(self, reads_of, direct):
        """A percentage next to a value Claude can work out by itself gives the base away."""
        safe = direct + self.fixed

        def known(a: Area) -> bool:
            return not any(_inside(a, d) for d in safe) and not (a.size == 1 and self.derived.has(a.sheet, a.c0, a.r0))
        mine = [(cell, reads, unknown) for cell, (reads, unknown) in reads_of.items()
                if cell in self.derived_percent or any(p.area.sheet == cell[0] and p.area.has(cell[1], cell[2]) and not p.allow_write
                                                       for p in self.percent)]
        changed = True
        while changed:
            changed, rest = False, []
            for cell, reads, unknown in mine:
                if unknown or any(self.exposed.touches(a) for a in reads) or \
                        (cell not in self.derived_percent and any(known(a) for a in reads)):
                    self.exposed.add(*cell)
                    changed = True
                else:
                    rest.append((cell, reads, unknown))
            mine = rest

    def warnings(self) -> list[str]:
        out = []
        if self.exposed.columns:
            s, c, r = next(self.exposed.each())
            out.append(t("privacy_exposed", where=area_name(self.doc, Area(s, c, r, c, r)), count=sum(map(len, self.exposed.columns.values()))))
        if self.feeds_unknown:
            out.append(t("privacy_base_unknown"))
        return out

    def _spill(self, cell, rows, cols, reads_of, used):
        """Values without a formula right next to a protected array formula belong to its result."""
        s, c0, r0 = cell
        block = Area(s, c0, r0, min(c0 + cols - 1, used.c1), min(r0 + rows - 1, used.r1))
        if block.c1 < block.c0 or block.r1 < block.r0 or block.size > 200_000:
            return
        for r in range(block.r0, block.r1 + 1):
            for c in range(block.c0, block.c1 + 1):
                if (s, c, r) not in reads_of:
                    self.derived.add(s, c, r)

    def _pivot_tables(self) -> list[tuple[Area, Area | None]]:
        out = []
        for i in range(self.doc.Sheets.Count):
            tables = self.doc.Sheets.getByIndex(i).DataPilotTables
            for n in tables.ElementNames:
                p = tables.getByName(n)
                try:
                    source = from_range_address(p.SourceRange)
                    source = source if source.size > 1 else None
                except Exception:
                    source = None
                out.append((from_range_address(p.OutputRange), source))
        return out

    def _reads(self, a: Area, direct: list[Area]) -> bool:
        return any(a.cross(d) for d in direct) or self.derived.touches(a)

    def _percent_of(self, reads: list[Area]) -> int | None:
        """Index of the one percent rule all these areas lie in, if its base is a single number."""
        found = set()
        for a in reads:
            hit = None
            if any(a.cross(h) for h in self.hidden + self.pivots):
                return None
            for k, p in enumerate(self.percent):
                top = p.heading.r0 if p.heading else p.area.r0
                if p.base_area is not None and p.base_area.size > 1:
                    continue
                if a.sheet == p.area.sheet and p.area.c0 <= a.c0 and a.c1 <= p.area.c1 and top <= a.r0 and a.r1 <= p.area.r1:
                    hit = k
            if hit is None and a.size == 1:
                hit = self.derived_percent.get((a.sheet, a.c0, a.r0))
            found.add(hit)
        return found.pop() if len(found) == 1 else None

    # ------------------------------------------------------------ showing

    def _base(self, k: int, row: int) -> float | None:
        p = self.percent[k]
        if p.base is not None:
            return p.base or None
        a = p.base_area
        r = a.r0 if a.rows == 1 else row
        if a.cols != 1 or not a.has(a.c0, r):
            return None
        cell = self.doc.Sheets.getByIndex(a.sheet).getCellByPosition(a.c0, r)
        if cell.getError() or cell.Type.value in ("TEXT", "EMPTY"):
            return None
        return cell.Value or None

    def _as_percent(self, k: int, row: int, value) -> str:
        base = self._base(k, row)
        if base is None or isinstance(value, (bool, str)) or value is None:
            return HIDDEN
        return t("percent", number=f"{value / abs(base) * 100:.2f}")

    def is_hidden(self, s: int, c: int, r: int) -> bool:
        return any(a.sheet == s and a.has(c, r) for a in self.hidden + self.pivots)

    def touches(self, a: Area) -> bool:
        """Does the area hold anything protected?"""
        return self.active and self._reads(a, self.hidden + self.pivots + self.inputs + [p.area for p in self.percent])

    def mask(self, a: Area, rows: list[list[cells.Cell]]) -> list[list[cells.Cell]]:
        if not self.active:
            return rows
        hidden = [x for h in self.hidden + self.pivots if (x := a.cross(h))]
        percent = [(k, x) for k, p in enumerate(self.percent) if (x := a.cross(p.area))]
        inputs = [x for h in self.inputs if (x := a.cross(h))]
        near = self.derived.touches(a)
        if not hidden and not percent and not near and not inputs:
            return rows
        out = []
        for i, line in enumerate(rows):
            r, new = a.r0 + i, []
            for j, cell in enumerate(line):
                c = a.c0 + j
                if any(h.has(c, r) for h in hidden):
                    cell = cells.Cell(HIDDEN, None, True)
                elif k := next((k + 1 for k, x in percent if x.has(c, r)), 0):
                    if cell.value != "" or cell.formula:
                        gives_away = self.exposed.has(a.sheet, c, r)
                        cell = cells.Cell(HIDDEN if gives_away else self._as_percent(k - 1, r, cell.value), None, True)
                elif any(h.has(c, r) for h in inputs) and not any(f.sheet == a.sheet and f.has(c, r) for f in self.fixed):
                    if cell.value != "" or cell.formula:
                        cell = cells.Cell(HIDDEN, None, True)
                elif near and self.derived.has(a.sheet, c, r):
                    k2 = None if self.exposed.has(a.sheet, c, r) else self.derived_percent.get((a.sheet, c, r))
                    shown = HIDDEN if k2 is None else self._as_percent(k2, r, cell.value)
                    cell = cells.Cell(shown, cell.formula, True)
                new.append(cell)
            out.append(new)
        return out

    def scrub(self, doc, copy):
        """Replace protected contents in a temporary copy, so that nothing drawn from it can show them."""
        if not self.active:
            return
        blocks = self.hidden + self.pivots + self.inputs + [p.area for p in self.percent]
        rows: dict[int, set[int]] = {}
        for s in range(doc.Sheets.Count):
            used = used_area(doc, s)
            sheet = copy.Sheets.getByIndex(s)
            for b in blocks:
                if a := used.cross(b):
                    rows.setdefault(s, set()).update(range(a.r0, a.r1 + 1))
                    shown = self.mask(a, cells.raw(doc, a))
                    rng = get_range(copy, a)
                    rng.clearContents(1 | 2 | 4 | 8 | 16)
                    rng.setDataArray(tuple(tuple(str(x.value) for x in line) for line in shown))
            notes = sheet.Annotations
            for i in reversed(range(notes.Count)):
                p = notes.getByIndex(i).Position
                if self.is_protected(s, p.Column, p.Row):
                    notes.removeByIndex(i)
            self._drop_charts(doc, copy, s)
            self._drop_shapes(sheet, s)
        for s, c, r in self.derived.each():
            rows.setdefault(s, set()).add(r)
            one = Area(s, c, r, c, r)
            cell = copy.Sheets.getByIndex(s).getCellByPosition(c, r)
            try:
                cell.String = str(self.mask(one, cells.raw(doc, one))[0][0].value)
            except Exception:                       # part of an array formula: drop the whole array
                cur = copy.Sheets.getByIndex(s).createCursorByRange(cell)
                cur.collapseToCurrentArray()
                cur.clearContents(1 | 2 | 4 | 16)
                cell.String = HIDDEN
        # an automatic height was fitted to the real text; fit it to what is there now
        for s, wanted in rows.items():
            sheet = copy.Sheets.getByIndex(s)
            for r0, r1 in _runs(wanted):
                block = sheet.getCellRangeByPosition(0, r0, 0, r1).Rows
                if block.OptimalHeight:
                    block.OptimalHeight = True
                else:
                    for i in range(block.Count):
                        if block.getByIndex(i).OptimalHeight:
                            block.getByIndex(i).OptimalHeight = True

    def _drop_shapes(self, sheet, s: int):
        """Form controls can show a cell; text boxes on hidden cells belong to them."""
        page = sheet.DrawPage
        for i in reversed(range(page.Count)):
            shape = page.getByIndex(i)
            try:
                a = shape.Anchor.CellAddress if s not in self.sheets_hidden else None
                gone = a is None or self.is_protected(s, a.Column, a.Row)
            except Exception:                       # tied to the page, not to a cell
                gone = False
            if gone or s in self.sheets_hidden or shape.ShapeType == "com.sun.star.drawing.ControlShape":
                page.remove(shape)

    def _drop_charts(self, doc, copy, s: int):
        """Charts keep only if the original one is known to read nothing protected."""
        original, charts = doc.Sheets.getByIndex(s).Charts, copy.Sheets.getByIndex(s).Charts
        for n in charts.ElementNames:
            areas = [from_range_address(x) for x in original.getByName(n).Ranges] if original.hasByName(n) else []
            if not areas or any(self.touches(a) for a in areas):
                charts.removeByName(n)

    def is_protected(self, s, c, r) -> bool:
        return self.touches(Area(s, c, r, c, r))

    # ------------------------------------------------------------ changes that could open a way around

    def check_settled(self, old: "Shield", shift=None):
        """After a change by Claude: every rule must hang where it hung, or exactly where the change
        should have moved it. shift(area) lists the places that are right."""
        if shift is None:
            fine = self.rules_at() == old.rules_at()
        else:
            fine = len(self.anchors) == len(old.anchors) and all(n in shift(o) for o, n in zip(old.anchors, self.anchors))
        if not fine:
            raise CalcError("privacy_moved")
        if any(n > o for o, n in zip(old.lookalikes, self.lookalikes)):
            raise CalcError("privacy_lookalike")

    def may_compare(self, sheet: int):
        """For matching headings: a hit or a miss on a private cell would confirm a guess."""
        return (lambda c, r: not self.is_protected(sheet, c, r)) if self.active else None

    @property
    def may_be_heading(self):
        """The same for resolve(), on any sheet."""
        return (lambda s, c, r: not self.is_protected(s, c, r)) if self.active else None

    def is_direct(self, s: int, c: int, r: int) -> bool:
        """Private by a rule itself, whatever the cell will hold."""
        return self.is_hidden(s, c, r) or any(p.area.sheet == s and p.area.has(c, r) for p in self.percent)

    def rules_at(self):
        """Where the rules point. A change by Claude must never move them."""
        return (self.hidden, [(p.area, p.heading, p.base, p.base_area) for p in self.percent])

    def check_write(self, a: Area):
        if not self.active:
            return
        for p in self.percent:
            if a.cross(p.area) and not p.allow_write:
                raise CalcError("privacy_no_write", where=area_name(self.doc, a))
        for f in self.fixed:
            if a.cross(f):
                raise CalcError("privacy_heading", where=area_name(self.doc, f))
        if any(not p.allow_write for p in self.percent if p.base_area) and any(a.cross(f) for f in self.feeds):
            raise CalcError("privacy_base", where=area_name(self.doc, a))

    def check_move(self, sheet: int, touched: Area | None = None):
        """Before inserting, deleting, moving or sorting cells."""
        if not self.active:
            return
        if sheet in self.pinned or sheet in self.sheets_hidden or (touched is not None and self.touches(touched)):
            raise CalcError("privacy_no_move")

    def check_rows(self, a: Area):
        """Before contents change rows inside the area. That is safe only for private areas that hold all its rows (a column
        under a heading); from a smaller one a value would move to a place no rule covers."""
        for x in self.hidden + self.pivots + self.inputs + [p.area for p in self.percent]:
            if (y := a.cross(x)) and (y.r0, y.r1) != (a.r0, a.r1):
                raise CalcError("privacy_no_move")


def shield_for(doc, link) -> Shield:
    """Raises when the settings are broken or a rule matches nothing; nobody reads the workbook then."""
    cfg = config.load()
    if not cfg.privacy:
        return Shield(doc, [])
    from .history import track          # "Save as" under another name must not shake the rules off
    names = [doc_name(doc), doc_path(doc), doc.Title, *track.names_of(link, doc)]
    return Shield(doc, [r for r in cfg.privacy if rule_matches(r, *names)], link.create)
