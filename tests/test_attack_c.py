"""Ways around the privacy rules found in a review. Each test says what must hold."""
import base64
import json
import os
import re
import struct
import time

import pytest
from com.sun.star.table import CellAddress

from calc_mcp import config as cfgmod
from calc_mcp import confirm, formulas, privacy, sheets
from calc_mcp import write as W
from calc_mcp.bridge import pv
from conftest import ROOT
from test_attack_b import other, show  # noqa: F401
from test_privacy import BASE, PRIVATE, PROFIT, PROFIT2, RULES, book, cell, clean, pdf_text  # noqa: F401


def T(r):
    return r.content[0].text


EXT = ['=SUMIF(C1:D1;1;Účet.A1)', '=AVERAGEIF(C1:D1;1;Účet.A1)', '=LOOKUP(1;C1:D1;Účet.A1)', '=SUMIF(D1:D2;1;Účet.A1)', '=SUMIFS(Účet.A1;C1:D1;1)',
       '=XLOOKUP(1;C1:D1;Účet.A1)', '=HLOOKUP(0;C1:D1;2;0)', '=MAXIFS(Účet.A1;C1:D1;1)', '=INDEX(Účet.A1;1;2)', '=INDEX(Účet.A1:A2;1;2)',
       '=VLOOKUP("Zůstatek";Účet.A1:A1;2;0)', '=SUM(Účet.A1:A1~Účet.C1)', '=CHOOSE(1;Účet.A1):Účet.C1', '=SUMX2MY2(C1:D1;Účet.A1)']


def test_functions_that_read_past_their_argument(book, tools):
    tools.ok("calc_write", range="Volný!C1", values=[[0, 1]])
    bad = {}
    for i, f in enumerate(EXT):
        r = tools("calc_write", range=f"Volný!A{i + 1}", values=[[f]]); v = T(r); print(f, v[:260])
        if "48731" in v: bad[f] = 1
    assert not bad


def test_second_try_direct(book, tools, other):
    p = other()
    for i in range(2):
        r = tools("calc_write", range="Volný!A1", values=[[f"='file://{p}'#$Účet.B1"]], allow_external=True); show(book, r)
    clean(T(r))


@pytest.mark.parametrize("v", [float("nan"), float("inf"), "0001-01-01", "9999-12-31", "x" * 70000, "\x00", "='", "=" + "(" * 3000, "={1;2}", "=A1:B2:C3"])
def test_odd_values(book, tools, v):
    r = tools("calc_write", range="Volný!A1", values=[[v]]); print(r.is_error, T(r)[:200])
    assert "Neoček" not in T(r) and "nexpected" not in T(r)


def test_reveal_row(book, tools):
    """hidden cells may not be counted through a table / name heading either"""
    book.NamedRanges.addNewByName("Osoby", "$Osobní.$A$1:$B$2", CellAddress(), 0)
    res = [tools("calc_read", range=f"Osoby[{g}]") for g in ("plat", "platy")]
    for r in res: print(r.is_error, T(r)[:150])
    assert res[0].is_error == res[1].is_error


def test_indirect_reads_any_file(book, tools, config):
    config("")
    p = ROOT / "poznamky.txt"; p.write_text("heslo-abc123\n")
    r = tools("calc_write", range="Volný!A1", values=[[f'''=INDIRECT("'file://{p}'#$poznamky.A1")''']]); show(book, r)
    assert "abc123" not in T(r)


@pytest.mark.parametrize("action", ["create_table", "name_range"])
def test_name_that_takes_over_the_rule(book, tools, action):
    """a table / name called like the sheet wins over the sheet in resolve()"""
    tools.ok("calc_write", range="Volný!A1", values=[["Zisk"], [1]])
    cell(book, "F9", "Volný").String = "krok uživatele"
    r = tools("calc_structure", action=action, range="Volný!A1:A2", name="Obchody"); print(T(r)[:300])
    print("names:", book.NamedRanges.ElementNames, book.DatabaseRanges.ElementNames, "user's step:", repr(cell(book, "F9", "Volný").String))
    t = T(tools("calc_read", range="Obchody!A1:C3")); print(t); clean(t)
    assert cell(book, "F9", "Volný").String == "krok uživatele"


def test_delete_the_heading_row_with_a_decoy_below(book, tools):
    print(T(tools("calc_write", range="Obchody!F2", values=[["Zisk"]]))[:200])
    print(T(tools("calc_structure", action="delete_rows", range="Obchody!D1:D1"))[:200])
    t = T(tools("calc_read", range="Obchody!A1:F3")); print(t); clean(t)


def test_sort_is_a_comparison(book, tools):
    res = []
    for guess in (40000, 60000):
        tools.ok("calc_write", range="Volný!A1", values=[["=Účet.$B$1"], [guess]])
        r = tools("calc_structure", action="sort", range="Volný!A1:A2", by=["A"], has_header=False); print(T(r)[:200])
        rows = tools.ok("calc_read", range="Volný!A1:A2")["rows"]; print(guess, rows); res.append(rows[0] == ["•••"])
    assert res[0] == res[1]


def test_restore_into_a_shifted_place(book, tools):
    tools.ok("calc_write", range="Volný!A1", values=[["start"]])
    v = tools.ok("calc_history", action="versions")["versions"]; print(v)
    print(T(tools("calc_structure", action="insert_columns", range="Obchody!A:A"))[:200])
    r = tools("calc_restore", range="Obchody!B2:B3", version=v[-1]); print(T(r)[:300])
    clean(T(r) + T(tools("calc_read", range="Obchody!A1:D3")))


def test_history_and_undo_hold(book, tools):
    tools.ok("calc_write", range="Volný!A1", values=[["=Účet.B1"]])
    cell(book, "B1", "Účet").Value = BASE
    for a in (dict(), dict(author="user"), dict(range="Účet"), dict(range="Obchody")):
        clean(T(tools("calc_history", **a)))
    clean(T(tools("calc_undo")))
    for a in ("copy", "move"):
        clean(T(tools("calc_structure", action=a, range="Účet!B1", to="Volný!A5")))
    clean(T(tools("calc_structure", action="copy_sheet", name="Účet", new_name="K")) + T(tools("calc_read", range="Volný")))


def test_history_after_the_user_inserts_a_column(book, tools):
    tools.ok("calc_write", range="Volný!A1", values=[["=Účet.B1"]])
    book.Sheets.getByName("Obchody").Columns.insertByIndex(0, 1)
    t = T(tools("calc_history", range="Obchody")); print(t); clean(t)
    book.Sheets.getByName("Obchody").Columns.removeByIndex(0, 1)
    clean(T(tools("calc_history")))


ARGS = ["X", "R;X", "X;R", "R;1;X", "1;R;X", "R;X;R", "X;R;1", "R;R;X", "X;1", "1;X", "X;1;1", "X;1;2", "X;2;1", "1;X;2", "R;\">0\";X", "X;R;R", "1;X;R", "1;1;X", "R;X;1", "1;R;X;1", "R;1;X;0"]
SKIP = {"RAND", "RAND.NV", "RANDARRAY", "RANDBETWEEN.NV", "NOW", "TODAY", "DDE", "WEBSERVICE", "GOALSEEK", "BAHTTEXT"}

def test_every_function_for_hidden_reads(book, link):
    """no formula that the shield calls harmless may change when the hidden cell changes"""
    fs = sorted(f for f in formulas.function_names(link.create) if f[:1].isalpha() and f not in SKIP)
    s = book.Sheets.getByName("Volný"); u = book.Sheets.getByName("Účet")
    u.getCellRangeByName("A1").Value = 1; u.getCellRangeByName("C1").Value = 1
    s.getCellRangeByName("A1:B2").setDataArray(((1.0, 1.0), (1.0, 1.0)))
    todo = [f"={f}({a.replace('X', x).replace('R', r)})" for f in fs for a in ARGS for x, r in (("Účet.A1", "$A$1:$B$1"), ("Účet.A1:A2", "$A$1:$B$2"))]
    print(len(todo))
    n = 200
    todo += ["=1"] * (-len(todo) % n)
    rng = s.getCellRangeByPosition(3, 0, 3 + len(todo) // n - 1, n - 1)
    rng.setFormulaArray(tuple(tuple(todo[r::n]) for r in range(n)))
    vals = []
    for v in (0.5, 3.0, 48731.0):
        u.getCellRangeByName("B1").Value = v
        book.calculateAll()
        vals.append(rng.getDataArray())
    shield = privacy.shield_for(book, link)
    bad = [todo[c * n + r] if False else rng.getCellByPosition(c, r).Formula for r in range(n) for c in range(len(vals[0][0]))
           if len({v[r][c] for v in vals}) > 1 and not shield.is_protected(3, 3 + c, r)]
    print(bad)
    assert not bad
