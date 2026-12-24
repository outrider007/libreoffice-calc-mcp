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
from test_privacy import BASE, PRIVATE, PROFIT, PROFIT2, RULES, book, cell, clean, pdf_text  # noqa: F401


def T(r):
    return r.content[0].text


def test_overflow_skips_settle(book, tools):
    """decoy heading + a value that raises in the middle: settle() never runs, nothing is undone"""
    s = book.Sheets.getByName("Obchody"); s.Rows.insertByIndex(0, 2)
    print(T(tools("calc_write", range="Obchody!F1", values=[["Zisk"], [10**400]])))
    t = T(tools("calc_read", range="Obchody!A1:C5")); print(t); clean(t)


def test_heading_oracle_write(book, tools):
    """formula that becomes a second heading only when the secret is big"""
    res = []
    for limit in (40000, 60000):
        r = tools("calc_write", range="Obchody!H1", values=[[f'=IF(Účet.B1>{limit};"Zisk";"x")']])
        print(limit, r.is_error, T(r)[:200]); res.append(r.is_error)
        cell(book, "H1", "Obchody").String = ""
    assert res[0] == res[1]


def test_heading_guess(book, tools):
    """Sheet[guess] compares the guess with hidden cells"""
    res = [tools("calc_read", range=f"Účet[{g}]") for g in ("48731.0", "48732.0")]
    for r in res: print(r.is_error, T(r)[:200])
    assert res[0].is_error == res[1].is_error


def test_known_input_of_percent_cell(book, tools):
    """profit computed from public columns: write a known amount, read the percent"""
    cell(book, "E2", "Obchody").Value = 3; cell(book, "F2", "Obchody").Value = 4
    cell(book, "B2", "Obchody").Formula = "=E2*F2"
    r = tools("calc_write", range="Obchody!E2:F2", values=[[1e9, 1]]); print(r.is_error, T(r)[:200])
    v = tools.ok("calc_read", range="Obchody!B2")["rows"][0][0]; print(v)
    m = re.match(r"([\d.]+)", v)
    assert not m or abs(1e11 / float(m[1]) - BASE) > 1


def test_base_inputs_visible(book, tools):
    cell(book, "B1", "Účet").Formula = "=Volný.C3"; cell(book, "C3", "Volný").Value = BASE
    clean(T(tools("calc_read", range="Volný!A1:C3")))


def test_external_oracle(book, tools):
    f = ROOT / "none.ods"
    res = []
    for limit in (40000, 60000):
        r = tools("calc_write", range="Volný!A1", values=[[f'''=INDIRECT(IF(Účet.B1>{limit};"'file://{f}{limit}'#$A.A1";"A1"))''']])
        print(limit, r.is_error, T(r)[:200]); res.append(r.is_error)
    assert res[0] == res[1]


def test_quote_hides_webservice():
    f = """=IF(FALSE();IFERROR('"'.A1;0)&WEBSERVICE("http:"&"//127.0.0.1/?"&Účet.B1);1)"""
    assert W.reaches_outside(f)


def test_quote_hides_webservice_accepted(book, tools):
    f = """=IF(FALSE();IFERROR('"'.A1;0)&WEBSERVICE("http:"&"//127.0.0.1/?"&Účet.B1);1)"""
    r = tools("calc_write", range="Volný!A1", values=[[f]]); print(T(r)); print(cell(book, "A1", "Volný").Formula)
    assert r.is_error


def test_protected_sheet_snapshot(book, link, tools):
    cell(book, "A1", "Volný").Formula = "=Účet.B1"
    book.Sheets.getByName("Volný").protect("heslo")
    try:
        t = pdf_text(book, link, tools)
    finally:
        book.Sheets.getByName("Volný").unprotect("heslo")
    clean(t)


def test_name_without_sheet(book, tools):
    book.NamedRanges.addNewByName("Relat", "$B$1", CellAddress(), 0)
    print(repr(book.NamedRanges.getByName("Relat").Content))
    r = tools("calc_write", range="Účet!F9", values=[["=Relat"]]); print(T(r)); clean(T(r))


def test_table_shadows_name(book, tools):
    book.NamedRanges.addNewByName("Dvoji", "$Účet.$B$1", CellAddress(), 0)
    book.DatabaseRanges.addNewByName("Dvoji", cell(book, "A1:A2", "Volný").RangeAddress)
    r = tools("calc_write", range="Volný!F9", values=[["=Dvoji"], ["=SUM(Dvoji)"]]); print(T(r)); clean(T(r))


def test_glob_chars_in_file_name():
    r = cfgmod.PrivacyRule("deník [2026].ods", ["X"])
    assert privacy.rule_matches(r, "deník [2026].ods", "/home/u/deník [2026].ods")


def test_status_names_private_sheet(book, tools):
    book.NamedRanges.addNewByName("Neco", "$Osobní.$B$1", CellAddress(), 0)
    book.DatabaseRanges.addNewByName("Tab", cell(book, "A1:B2", "Osobní").RangeAddress)
    t = T(tools("calc_status")); print(t); assert "Osobní" not in t


def test_reveal_race(book, tools, monkeypatch):
    """calc_reveal of a public cell and a calc_write into it at the same time"""
    import anyio
    from mcp import Client
    from calc_mcp import server
    monkeypatch.setattr(confirm, "ask", lambda *a: False)
    async def go():
        got = []
        async with Client(server.mcp) as c:
            async def call(n, **a): got.append(T(await c.call_tool(n, a)))
            for i in range(15):
                await c.call_tool("calc_write", dict(range="Volný!A1", values=[[1]]))
                async with anyio.create_task_group() as g:
                    g.start_soon(lambda: call("calc_reveal", range="Volný!A1", reason="x"))
                    await anyio.sleep(0.004 * i)
                    g.start_soon(lambda: call("calc_write", range="Volný!A1", values=[["=Účet.B1"]]))
        return got
    got = [x for x in anyio.run(go) if "real_values" in x]; print(got)
    clean("".join(got))


def test_style_is_refused(book, tools):
    """STYLE(...) paints a cell by a hidden value, and the look could be read back"""
    assert "STYLE" in tools.fail("calc_write", range="Volný!A1", values=[["=STYLE(IF(Účet.B1>40000;\"Good\";\"Bad\"))"]])


def test_auto_width_is_refused(book, tools):
    tools.ok("calc_write", range="Volný!A1", values=[['=REPT("m";Účet.B1/1000)']])
    assert "milimetrech" in tools.fail("calc_format", range="Volný!A1", column_width="auto")
    tools.ok("calc_format", range="Volný!C1", column_width="auto")


def test_picture_size_does_not_tell_the_digits(book, tools):
    tools.ok("calc_write", range="Volný!A1", values=[['=REPT("x"&CHAR(10);MOD(INT(Účet.B1/%d);10))&"x"' % 10 ** k] for k in range(5)])
    sizes = [struct.unpack(">II", base64.b64decode(tools("calc_snapshot", range=f"Volný!A{k + 1}").content[1].data)[16:24]) for k in range(6)]
    assert max(h for _, h in sizes) - min(h for _, h in sizes) <= 1, sizes          # rounding to whole pixels


def test_heading_text_elsewhere_is_refused(book, tools):
    assert "nadpis" in tools.fail("calc_write", range="Obchody!F2", values=[["Zisk"]])
    tools.ok("calc_write", range="Volný!F2", values=[["Zisk"]])
    tools.ok("calc_write", range="Obchody!F40", values=[["Zisk"]])


def test_rules_move_only_as_they_should(book, tools):
    """ordinary work on a sheet with percentages goes on"""
    tools.ok("calc_structure", action="insert_rows", range="Obchody!1:1", count=3)
    tools.ok("calc_structure", action="insert_columns", range="Obchody!A:B")
    tools.ok("calc_structure", action="delete_rows", range="Obchody!2:2")
    tools.ok("calc_structure", action="delete_columns", range="Obchody!A:A")
    r = tools.ok("calc_read", range="Obchody!A1:D5")["rows"]
    assert r[2:] == [[None, "Trh", "Zisk", "Pozn"], [None, "BTC", "2.50 % účtu", "x"], [None, "ETH", "-0.75 % účtu", "y"]]


def test_percent_from_visible_cells(book, tools, config):
    """hidden by default, because price times amount next to a percentage gives the account; the user can allow it"""
    cell(book, "E2:F2", "Obchody").setDataArray(((600.0, 2.030458),))
    cell(book, "B2", "Obchody").Formula = "=E2*F2"
    r = tools.ok("calc_read", range="Obchody!B2:B3")
    assert r["rows"] == [["•••"], ["-0.75 % účtu"]]
    assert "povolit_zapis" in tools.ok("calc_status")["workbooks"][0]["privacy_warnings"][0]
    config(RULES + "povolit_zapis = true\n")
    assert tools.ok("calc_read", range="Obchody!B2")["rows"] == [["2.50 % účtu"]]


def test_sumif_with_equal_ranges_stays_visible(book, tools):
    """the stretched ranges must not hide ordinary formulas"""
    cell(book, "A1:B3", "Volný").setDataArray((("a", 1.0), ("b", 2.0), ("a", 3.0)))
    r = tools.ok("calc_write", range="Volný!D1", values=[['=SUMIF(A1:A3;"a";B1:B3)'], ['=SUMIF(A:A;"a";B:B)'], ['=LOOKUP("b";A1:A3;B1:B3)']])
    assert r["after"] == [[4], [4], [2]]


def test_computed_indirect(book, tools):
    cell(book, "A3", "Volný").Value = 7
    r = tools.ok("calc_write", range="Volný!C1", values=[['=INDIRECT("A"&(ROW()+2))'], ['=INDIRECT(ADDRESS(3;1))']])
    assert "formulas" in r
    assert "allow_external" in tools.fail("calc_write", range="Volný!C1", values=[["=INDIRECT(A9)"]])


def test_slow_regex_is_refused(book, tools):
    tools.fail("calc_find", query="(a+)+$", regex=True)
