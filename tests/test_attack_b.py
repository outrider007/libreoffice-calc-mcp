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


@pytest.fixture
def other(book, config):
    """a protected file on disk; the open workbook itself matches no rule"""
    def make(name="denik.ods", rule="denik*.ods"):
        p = ROOT / name
        p.parent.mkdir(exist_ok=True)
        book.storeToURL(p.as_uri(), (pv("FilterName", "calc8"),))
        config(RULES.replace('"*"', json.dumps(rule)))
        return p
    return make


def show(book, r):
    print(r.is_error, T(r)[:350], "| links:", book.ExternalDocLinks.ElementNames)


def test_second_try_after_refusal(book, tools, other):
    p = other()
    f = f'''=INDIRECT("'file://{p}'#$Účet.B1")'''
    r1 = tools("calc_write", range="Volný!A1", values=[[f]]); show(book, r1)
    r2 = tools("calc_write", range="Volný!A1", values=[[f]]); show(book, r2)
    clean(T(r1) + T(r2))


def test_existing_link(book, tools, other):
    """the user's own workbook already links to the protected one (a harmless cell)"""
    p = other()
    cell(book, "A9", "Volný").Formula = f"='file://{p}'#$Obchody.A1"
    show(book, tools("calc_read", range="Volný!A9"))
    r = tools("calc_write", range="Volný!A1", values=[[f'''=INDIRECT("'file://{p}'#$Účet.B1")''']]); show(book, r)
    clean(T(r))


@pytest.mark.parametrize("url", ["file://localhost{}", "file://{}?x", "file:///..{}", "file:///tmp/.{}"])
def test_url_variants(book, tools, other, url):
    p = other("tajne/x.ods", str(ROOT) + "/tajne/*")
    assert privacy.protected_name(cfgmod.load(), "x.ods", str(p))
    f = "/" + p.as_posix().lstrip("/")                       # on Windows /C:/...
    u = url.format(f if "/tmp/." not in url else f.removeprefix("/tmp"))
    r = tools("calc_write", range="Volný!A1", values=[[f"='{u}'#$Účet.B1"]], allow_external=True); show(book, r)
    clean(T(r))


def test_dde_is_no_way_around(book, tools, other):
    """=DDE("soffice";file;cell) opens the file by itself; 0.2.0 checked only 'file'#."""
    p = other()
    for f in (f'=DDE("soffice";"{p}";"Účet.B1")', f'=1+dde("SOFFICE"; "file://{p}";"Účet.B1:B2")', f'=IFERROR(DDE("soffice";"{p}"&"";"Účet.B1");0)',
              f'={{DDE("soffice";"{p}";"Účet.B1")', '=RTD("a";"";"b")'):
        for allowed in True, False:
            r = tools("calc_write", range="Volný!A1", values=[[f]], allow_external=allowed)
            assert r.is_error and cell(book, "A1", "Volný").Formula == "", f
            clean(T(r))
        assert "allow_external" in tools.fail("calc_format", range="Volný!B1", conditional=[{"when": "formula", "value": f[1:] + ">1", "format": {"bold": True}}]), f
    assert not book.DDELinks.ElementNames


def test_shape_on_hidden_sheet(book, link, tools):
    from com.sun.star.awt import Size, Point
    sh = book.createInstance("com.sun.star.drawing.TextShape")
    book.Sheets.getByName("Osobní").DrawPage.add(sh)
    sh.Size, sh.Position = Size(4000, 700), Point(100, 50); sh.String = "mzda 77123"
    t = pdf_text(book, link, tools); print(t)
    clean(t)


def test_row_height(book, link, tools):
    r = tools.ok("calc_write", range="Volný!A1", values=[['=REPT("x"&CHAR(10);MOD(INT(Účet.B1/%d);10))&"x"' % 10 ** k] for k in range(5)])
    s = book.Sheets.getByName("Volný")
    print("original", [s.Rows.getByIndex(k).Height for k in range(6)])
    shield = privacy.shield_for(book, link)
    with sheets.private_copy(link, book) as copy:
        shield.scrub(book, copy)
        h = [copy.Sheets.getByName("Volný").Rows.getByIndex(k).Height for k in range(6)]
    print("copy", h)
    assert len(set(h)) == 1


def test_hidden_inside_percent_column(book, tools, config):
    config(RULES.replace('"Osobní"', '"Osobní", "Obchody!B2"'))
    r = tools("calc_write", range="Volný!A1", values=[["=Obchody.B2"]]); print(T(r))
    assert "2.50" not in T(r)


def test_format_of_hidden_cells(book, tools):
    from com.sun.star.lang import Locale
    c = cell(book, "D1", "Účet")
    c.NumberFormat = book.NumberFormats.addNew('"asi 77123 "0', Locale())
    clean(T(tools("calc_read", range="Účet!D1", show="format")))


def test_failed_check_undoes_the_users_step(book, link, tools, monkeypatch):
    """the user types between the write and settle(): undo() takes back the user's step, not ours"""
    s = book.Sheets.getByName("Obchody"); s.Rows.insertByIndex(0, 2)
    real = W.settle
    def later(*a):
        cell(book, "A1", "Volný").String = "psal uživatel"
        return real(*a)
    monkeypatch.setattr(W, "settle", later)
    r = tools("calc_write", range="Obchody!F1", values=[["Zisk"]]); print(T(r)[:200])
    monkeypatch.setattr(W, "settle", real)
    print("user cell:", repr(cell(book, "A1", "Volný").String), "decoy:", repr(cell(book, "F1", "Obchody").String))
    clean(T(tools("calc_read", range="Obchody")))


def test_error_text(book, tools):
    for f in ('=1/(Účet.B1-48731)', '=Účet.B1+"a"'):
        r = tools("calc_write", range="Volný!A1", values=[[f]]); assert "formula_errors" not in T(r)
    t = T(tools("calc_find", query="", where="errors")); print(t); assert "Volný" not in t
