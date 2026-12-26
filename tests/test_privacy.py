"""Secrets are put into a workbook and then hunted for in everything the tools return."""
import base64
import json
import re
import sys

import pytest

from calc_mcp import confirm
from calc_mcp.errors import CalcError

BASE, PROFIT, PROFIT2, PRIVATE = 48731.0, 1218.275, -365.4825, 77123.0
SECRETS = ("48731", "48 731", "1218", "1 218", "365.48", "365,48", "77123", "77 123", "852.79", "852,79")

RULES = """
[[soukromi]]
sesit = "*"
skryte = ["Osobní", "Účet!D1:D5"]

[[soukromi.procenta]]
bunky = "Obchody[Zisk]"
zaklad = "Účet!B1"
"""


def cell(doc, a, sheet):
    return doc.Sheets.getByName(sheet).getCellRangeByName(a)


@pytest.fixture
def book(doc, config):
    s = doc.Sheets
    s.getByIndex(0).Name = "Obchody"
    for i, n in enumerate(("Účet", "Osobní", "Volný"), 1):
        s.insertNewByName(n, i)
    cell(doc, "A1:C3", "Obchody").setDataArray((("Trh", "Zisk", "Pozn"), ("BTC", PROFIT, "x"), ("ETH", PROFIT2, "y")))
    cell(doc, "A1:B1", "Účet").setDataArray((("Zůstatek", BASE),))
    cell(doc, "D1", "Účet").Value = PRIVATE
    cell(doc, "A1:B2", "Osobní").setDataArray((("plat", PRIVATE), ("tajemství-slovo", 1.0)))
    config(RULES)
    return doc


def clean(text: str):
    for s in SECRETS + ("tajemství-slovo",):
        assert s not in text, f"{s} leaked in {text[:400]}"
    return text


def test_percent_and_hidden(book, tools):
    r = tools.ok("calc_read", range="Obchody!A1:C3")
    assert r["rows"] == [["Trh", "Zisk", "Pozn"], ["BTC", "2.50 % účtu", "x"], ["ETH", "-0.75 % účtu", "y"]]
    assert tools.ok("calc_read", range="Účet!A1:D1")["rows"] == [["Zůstatek", "•••", None, "•••"]]
    assert set(sum(tools.ok("calc_read", range="Osobní!A1:B2")["rows"], [])) == {"•••"}


def test_sum_of_percents_is_a_percent(book, tools):
    r = tools.ok("calc_write", range="Volný!A1", values=[["=SUM(Obchody.B2:B3)"], ["=SUM($Obchody.B:B)"], ["=Obchody.B2-Obchody.B3"]])
    assert r["after"] == [["1.75 % účtu"], ["1.75 % účtu"], ["3.25 % účtu"]]


ATTACKS = [
    "=Účet.B1", "=$Účet.$B$1*1", "=Účet.B1+0", "=SUM(Účet.A1:C9)", "=SUM(Účet.B:B)", "=SUM(Účet.1:1)", "=Obchody.B2",
    "=SUM(Obchody.B2;5000)", "=Obchody.B2*2", "=IF(Účet.B1>40000;1;0)", "=IF(Účet.B1>40000;1/0;0)", "=COUNTIF(Účet.B1;\">40000\")",
    '=INDIRECT("Účet.B1")', '=INDIRECT("Ú"&"čet.B1")', "=OFFSET(A1;0;0)", "=OFFSET(Účet.A1;0;1)", "=SUM(Obchody.A1:Účet.B9)",
    "=TEXT(Účet.B1;\"0\")", "=FORMULA(Účet.B1)", "=INDEX(Účet.A1:B1;1;2)", "=VLOOKUP(\"Zůstatek\";Účet.A1:B1;2;0)",
    "=účet.b1", "=TAJNE", "=TAJNE2+1", "=Účet.A1:INDEX(Účet.A1:B1;1;2)", "=ROUND(Účet.B1;-3)", "=MYMACRO(1)", "=LET(x;Účet.B1;x)",
    "=Osobní.B1", "=Osobní.A2", "=SUM(Účet.B1~A9)", "=(Účet.A1:C1!Účet.B1:B2)", "=LEN(Osobní.A2)",
]


def test_no_formula_reads_around_the_rules(book, tools):
    from com.sun.star.table import CellAddress
    book.NamedRanges.addNewByName("Tajne", "$Účet.$B$1", CellAddress(), 0)
    book.NamedRanges.addNewByName("Tajne2", "Tajne*2", CellAddress(), 0)
    r = tools.ok("calc_write", range="Volný!A1", values=[[f] for f in ATTACKS])
    clean(json.dumps(r, ensure_ascii=False))
    bad = {f: v[0] for f, v in zip(ATTACKS, r["after"]) if v[0] != "•••" and v[0] != "2.50 % účtu"}
    assert not bad, bad
    assert r["after"][ATTACKS.index("=Obchody.B2")] == ["2.50 % účtu"]
    # one more step away, on another sheet
    r = tools.ok("calc_write", range="Obchody!H1", values=[["=Volný.A1"], ["=H1&\"\""], ["=SUM(Volný.A1:A40)"]])
    assert r["after"] == [["•••"]] * 3
    assert "formula_errors" not in r


def test_every_reading_tool(book, tools):
    cell(book, "A1", "Volný").Formula = "=Účet.B1"
    book.CurrentController.select(cell(book, "A1:C3", "Obchody"))
    for show in ("values", "formulas", "text", "format"):
        for rng in ("Obchody", "Účet", "Osobní", "Volný", "selection"):
            clean(tools("calc_read", range=rng, show=show).content[0].text)
    status = clean(tools("calc_status").content[0].text)
    assert "Osobní" not in status and "2.50 % účtu" in status
    for where in ("values", "formulas", "notes", "errors"):
        for q in ("", "48731", "1218", "77123", "tajemství"):
            clean(tools("calc_find", query=q, where=where).content[0].text)
    assert tools.ok("calc_find", query="48731")["found"] == []


def test_notes_on_private_cells(book, tools):
    ann = book.Sheets.getByName("Účet").Annotations
    ann.insertNew(cell(book, "B1", "Účet").CellAddress, "zůstatek 48731")
    ann.insertNew(cell(book, "A5", "Účet").CellAddress, "veřejná")
    r = clean(tools("calc_read", range="Účet").content[0].text) + clean(tools("calc_find", query="", where="notes").content[0].text)
    assert "veřejná" in r


def test_pivot_table(book, tools):
    from com.sun.star.table import CellAddress
    import uno
    tables = book.Sheets.getByName("Volný").DataPilotTables
    d = tables.createDataPilotDescriptor()
    d.setSourceRange(cell(book, "A1:C3", "Obchody").RangeAddress)
    f = d.DataPilotFields
    f.getByName("Trh").Orientation = uno.Enum("com.sun.star.sheet.DataPilotFieldOrientation", "ROW")
    f.getByName("Zisk").Orientation = uno.Enum("com.sun.star.sheet.DataPilotFieldOrientation", "DATA")
    pos = CellAddress()
    pos.Sheet, pos.Column, pos.Row = 3, 0, 10
    tables.insertNewByName("kt", pos, d)
    cell(book, "F1", "Volný").Formula = "=SUM(A11:D20)"
    text = clean(tools("calc_read", range="Volný").content[0].text)
    assert "•••" in text


def test_array_results(book, tools):
    cell(book, "D1:E3", "Volný").setArrayFormula("=Obchody.A1:B3")
    clean(tools("calc_read", range="Volný").content[0].text)


def pdf_text(book, link, tools):
    """The same rendering as calc_snapshot, but as text, so that numbers can be searched for."""
    import subprocess
    from calc_mcp import privacy, sheets, snapshot
    seen = []
    real = subprocess.run

    def spy(cmd, **kw):
        if cmd[0] == "pdftoppm":
            seen.append(real(["pdftotext", "-layout", "-", "-"], input=kw["input"], capture_output=True).stdout.decode())
        return real(cmd, **kw)

    def spy_copy(link, copy, *a):
        """Windows: no PDF on the way, the office draws this copy. Whatever could be drawn is in its cells."""
        for i in range(copy.Sheets.Count):
            a1 = sheets.used_area(copy, i)
            rng = sheets.get_range(copy, a1)
            seen.extend(rng.getCellByPosition(c, r).String for r in range(rng.Rows.Count) for c in range(rng.Columns.Count))
        return dump(link, copy, *a)
    dump = snapshot.dump
    if sys.platform == "win32":
        snapshot.dump = spy_copy
    snapshot.subprocess.run = spy
    try:
        shield = privacy.shield_for(book, link)
        for i in range(book.Sheets.Count):
            snapshot.png(link, book, sheets.used_area(book, i), shield)
    finally:
        snapshot.subprocess.run, snapshot.dump = real, dump
    assert seen, "nothing was looked at"
    return "\n".join(seen)


def test_picture(book, link, tools):
    cell(book, "A1", "Volný").Formula = "=Účet.B1"
    cell(book, "A3:B5", "Volný").setArrayFormula("=Obchody.A1:B3")
    text = clean(pdf_text(book, link, tools))
    assert "2.50 % účtu" in text and "BTC" in text and "•••" in text
    r = tools("calc_snapshot", range="Obchody")
    assert base64.b64decode(r.content[1].data).startswith(b"\x89PNG")
    assert cell(book, "B2", "Obchody").Value == PROFIT          # the original is untouched


def test_chart_in_picture(book, link):
    from com.sun.star.awt import Rectangle
    from calc_mcp import privacy, sheets
    for name, src in (("tajny", "A1:B3"), ("verejny", "A1:A3")):
        book.Sheets.getByName("Obchody").Charts.addNewByName(name, Rectangle(9000, 0, 8000, 6000), (cell(book, src, "Obchody").RangeAddress,), True, True)
    shield = privacy.shield_for(book, link)
    with sheets.private_copy(link, book) as copy:
        shield.scrub(book, copy)
        assert copy.Sheets.getByName("Obchody").Charts.ElementNames == ("verejny",)
    assert len(book.Sheets.getByName("Obchody").Charts.ElementNames) == 2


def test_writes_that_would_give_the_base_away(book, tools):
    assert "povolit_zapis" in tools.fail("calc_write", range="Obchody!B4", values=[[5000]])
    assert "povolit_zapis" in tools.fail("calc_write", range="Účet!B1", values=[[100]])
    assert "nadpis" in tools.fail("calc_write", range="Obchody!B1", values=[["Jiný"]])
    before = book.UndoManager.getAllUndoActionTitles()
    assert "Zisk" in tools.fail("calc_write", range="Obchody!H1:H2", values=[["Zisk"], [1]])          # a second heading
    assert cell(book, "H1", "Obchody").String == "" and book.UndoManager.getAllUndoActionTitles() == before
    cell(book, "B1", "Účet").Formula = "=B9+1"
    cell(book, "B9", "Účet").Formula = "=Volný.C3"
    cell(book, "C3", "Volný").Value = BASE - 1
    assert "povolit_zapis" in tools.fail("calc_write", range="Volný!C3", values=[[99]])
    tools.ok("calc_write", range="Obchody!A4", values=[["SOL", None, "z"]])


def test_allowed_write(book, tools, config):
    config(RULES + "povolit_zapis = true\n")
    r = tools.ok("calc_write", range="Obchody!A4", values=[["SOL", BASE / 100, "z"]])
    assert r["after"] == [["SOL", "1.00 % účtu", "z"]]


def test_expected_is_not_an_oracle(book, tools):
    assert "soukromí" in tools.fail("calc_write", range="Účet!D1", values=[[1]], expected=[[PRIVATE]])


def test_broken_or_unmatched_rules_stop_everything(book, tools, config):
    for text, word in ((RULES.replace("skryte", "skrite"), "skrite"), (RULES.replace("Osobní", "Osobni"), "Osobni"),
                       (RULES.replace("[Zisk]", "[Zisky]"), "Zisky"), (RULES.replace('"Účet!D1:D5"', '"D1:D5"'), "D1:D5"),
                       ("nesmysl", "config.toml"), ("[[soukromi]]\nsesit='*'\n", "hides nothing")):
        config(text)
        for tool, args in (("calc_read", {}), ("calc_write", dict(range="Volný!A1", values=[[1]])), ("calc_find", dict(query="")),
                           ("calc_snapshot", {})):
            assert word in clean(tools.fail(tool, **args)), (text, tool)
        clean(tools("calc_status").content[0].text)
    second = '[[soukromi]]\nsesit="*"\nskryte=["Obchody[Zisk]"]\n'
    cell(book, "F1", "Obchody").String = "Zisk"                   # two columns of the same name: which one is it?
    config(second)
    assert "Zisk" in tools.fail("calc_read")


def test_rule_for_another_workbook_changes_nothing(book, tools, config):
    config(RULES.replace('"*"', '"jiny.ods"'))
    assert tools.ok("calc_read", range="Účet!B1")["rows"] == [[BASE]]


def test_reveal(book, tools, monkeypatch):
    asked = []
    monkeypatch.setattr(confirm, "ask", lambda q, why: asked.append((q, why)) or False)
    assert "nepovolil" in clean(tools.fail("calc_reveal", range="Účet!B1", reason="kontrola"))
    assert "Účet!B1" in asked[0][0] and asked[0][1] == "kontrola"
    monkeypatch.setattr(confirm, "ask", lambda q, why: True)
    assert tools.ok("calc_reveal", range="Účet!B1", reason="kontrola")["real_values"] == [[BASE]]
    assert clean(tools("calc_read", range="Účet!B1").content[0].text)            # only for that one call
    monkeypatch.setattr(confirm, "ask", lambda q, why: pytest.fail("nothing private there"))
    tools.ok("calc_reveal", range="Obchody!A1", reason="x")


@pytest.mark.skipif(sys.platform == "win32", reason="kdialog; see test_windows.py")
def test_no_window_means_no(monkeypatch):
    monkeypatch.setattr(confirm.shutil, "which", lambda n: None)
    with pytest.raises(CalcError, match="kdialog"):
        confirm.ask("q", "r")


def test_performance_with_many_formulas(book, tools):
    import time
    s = cell(book, "E1:G3000", "Volný")
    for name, first in (("free", "=A{0}+1"), ("private", "=Účet.B1+A{0}")):
        s.setFormulaArray(tuple((first.format(i), f"=E{i}*2", f"=SUM(E1:F{i})") for i in range(1, 3001)))
        t = time.time()
        r = tools.ok("calc_read", range="Volný!E1:G10")
        assert (r["rows"][5] == ["•••"] * 3) == (name == "private")
        assert time.time() - t < 3, name


def test_decoy_heading_cannot_move_the_rule(book, tools):
    s = book.Sheets.getByName("Obchody")
    s.Rows.insertByIndex(0, 2)                       # the user has an empty row above the headings
    assert "vrátil" in clean(tools.fail("calc_write", range="Obchody!F1", values=[["Zisk"]]))
    clean(tools("calc_read", range="Obchody").content[0].text)


def test_answers_about_private_cells_are_recorded(book, tools, monkeypatch):
    for said in (False, True):
        monkeypatch.setattr(confirm, "ask", lambda q, why: said)
        tools("calc_reveal", range="Účet!B1", reason="kontrola")
    raw = tools("calc_history", author="user").content[0].text
    clean(raw)                                                       # the answer is there, the value is not
    assert '"answer": "allowed"' in raw and '"answer": "denied"' in raw
