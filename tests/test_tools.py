"""Formatting, structure, files, destructive actions."""
import subprocess
import sys

import re

import pytest

from calc_mcp import sheets


def cell(doc, a, sheet=0):
    return doc.Sheets.getByIndex(sheet).getCellRangeByName(a)


def titles(doc):
    return doc.UndoManager.getAllUndoActionTitles()


def test_format(doc, tools):
    cell(doc, "A1:B3").setDataArray((("a", 1.0), ("b", 0.5), ("c", -2.0)))
    before = len(titles(doc))
    tools.ok("calc_format", range="A1:B1", format={"bold": True, "background": "#FFEEAA", "color": "#112233", "align": "center",
             "size": 14, "italic": True, "wrap": True}, border="outline", column_width=40, row_height="auto")
    a = cell(doc, "A1")
    assert (a.CharWeight, a.CellBackColor, a.CharColor, a.HoriJustify.value, a.CharHeight) == (150, 0xFFEEAA, 0x112233, "CENTER", 14)
    assert abs(a.Columns.getByIndex(0).Width - 4000) < 20 and a.TopBorder.OuterLineWidth > 0 and a.RightBorder.OuterLineWidth == 0
    assert len(titles(doc)) == before + 1 and titles(doc)[0].startswith("Claude: formát")
    tools.ok("calc_format", range="B2", format={"number_format": "0.0%"})
    assert cell(doc, "B2").String == "50,0%"
    tools.ok("calc_undo", steps=2)
    assert a.CharWeight == 100 and a.CellBackColor == -1


def test_wrong_format_changes_nothing(doc, tools):
    for bad in ({"bold": "yes"}, {"background": "red"}, {"nesmysl": 1}, {"align": "up"}, {"style": "Není"}):
        tools.fail("calc_format", range="A1", format={"italic": True, **bad})
    assert cell(doc, "A1").CharPosture.value == "NONE" and titles(doc) == ()


def test_conditional_validation_merge_freeze(doc, tools):
    cell(doc, "A1:A3").setDataArray(((1.0,), (-1.0,), (5.0,)))
    tools.ok("calc_format", range="A1:A3", conditional=[{"when": "<", "value": "0", "format": {"color": "#C00000"}}])
    c = cell(doc, "A1:A3").ConditionalFormat
    assert c.Count == 1 and c.getByIndex(0).Formula1 == "0"
    tools.ok("calc_format", range="B1:B3", validation={"kind": "list", "values": ["ano", "ne"], "message": "Jen ano/ne"})
    assert cell(doc, "B1").Validation.Type.value == "LIST" and cell(doc, "B1").Validation.getFormula1() == '"ano";"ne"'
    tools.ok("calc_format", range="D1:E1", merge=True)
    assert cell(doc, "D1:E1").IsMerged
    cell(doc, "D3:E3").setDataArray((("x", "y"),))
    assert "ztratily" in tools.fail("calc_format", range="D3:E3", merge=True)
    tools.ok("calc_format", range="B2", freeze=True)
    assert doc.CurrentController.hasFrozenPanes()
    tools.ok("calc_format", range="B2", freeze=False)
    assert "allow_external" in tools.fail("calc_format", range="A1", conditional=[{"when": "formula", "value": 'WEBSERVICE("http://x")="1"'}])


def test_rows_columns_sheets(doc, tools):
    cell(doc, "A1:A3").setFormulaArray((("1",), ("2",), ("=A1+A2",)))
    tools.ok("calc_structure", action="insert_rows", range="2:2", count=2)
    assert cell(doc, "A5").Formula == "=A1+A4"
    tools.ok("calc_structure", action="delete_rows", range="2:3")
    assert cell(doc, "A3").Formula == "=A1+A2"
    tools.ok("calc_structure", action="add_sheet", new_name="Můj list")
    tools.ok("calc_structure", action="copy_sheet", name="List1", new_name="Kopie")
    tools.ok("calc_structure", action="rename_sheet", name="Kopie", new_name="Archiv")
    tools.ok("calc_structure", action="move_sheet", name="Archiv", position=0)
    tools.ok("calc_structure", action="hide_sheet", name="Archiv")
    assert doc.Sheets.ElementNames == ("Archiv", "List1", "Můj list") and doc.CurrentController.ActiveSheet.Name == "List1"
    tools.ok("calc_structure", action="hide_sheet", name="Můj list")
    assert "skrýt" in tools.fail("calc_structure", action="hide_sheet", name="List1")
    tools.ok("calc_structure", action="show_sheet", name="Můj list")
    tools.ok("calc_destructive", action="delete_sheet", range="Můj list")
    assert "Můj list" not in doc.Sheets.ElementNames
    tools.ok("calc_undo")
    assert "Můj list" in doc.Sheets.ElementNames
    assert "použitý" in tools.fail("calc_structure", action="add_sheet", new_name="List1")


@pytest.fixture
def trades(doc):
    cell(doc, "A1:D4").setFormulaArray((("Datum", "Trh", "Kusy", "Hodnota"), ("5", "BTC", "3", "=C2*10"),
                                        ("7", "ETH", "1", "=C3*10"), ("6", "SOL", "2", "=C4*10")))
    cell(doc, "C4").CharWeight = 150
    return doc


def test_table_grows(trades, tools):
    doc = trades
    tools.ok("calc_structure", action="create_table", range="A1:D4", name="Obchody")
    cell(doc, "A6").String = "pod tabulkou"
    r = tools.ok("calc_structure", action="add_table_rows", name="Obchody", rows=[["2026-12-23", "ADA", 4], [9, "XRP", 5]])
    assert r["table_now"] == "List1!A1:D6" and [x[1:] for x in r["after"]] == [["ADA", 4, 40], ["XRP", 5, 50]]
    assert cell(doc, "D6").Formula == "=C6*10" and cell(doc, "C5").CharWeight == 150
    assert cell(doc, "A8").String == "pod tabulkou"           # what was below moved down, not over
    assert tools.ok("calc_read", range="Obchody[Trh]")["rows"] == [["BTC"], ["ETH"], ["SOL"], ["ADA"], ["XRP"]]
    tools.ok("calc_undo")
    assert cell(doc, "A6").String == "pod tabulkou" and cell(doc, "B5").String == ""
    assert sheets.from_range_address(doc.DatabaseRanges.getByName("Obchody").DataArea).r1 == 3


def test_sort_filter_group(trades, tools):
    doc = trades
    tools.ok("calc_structure", action="sort", range="A1:D4", by=[{"column": "Datum", "descending": True}])
    assert [r[1] for r in cell(doc, "A2:D4").getDataArray()] == ["ETH", "SOL", "BTC"] and cell(doc, "D2").Formula == "=C2*10"
    tools.ok("calc_structure", action="filter", range="A1:D4", criteria=[{"column": "Kusy", "when": ">=", "value": 2}])
    assert [cell(doc, "A1").Spreadsheet.Rows.getByIndex(i).IsVisible for i in (1, 2, 3)] == [False, True, True]
    tools.ok("calc_structure", action="clear_filter", range="A1:D4")
    assert cell(doc, "A1").Spreadsheet.Rows.getByIndex(1).IsVisible
    tools.ok("calc_structure", action="group", range="2:3")
    tools.ok("calc_structure", action="ungroup", range="2:3")


def test_copy_move_clear_name(trades, tools):
    doc = trades
    tools.ok("calc_structure", action="copy", range="C2:D2", to="G5")
    assert cell(doc, "H5").Formula == "=G5*10"
    tools.ok("calc_structure", action="move", range="G5:H5", to="G9")
    assert cell(doc, "H9").Formula == "=G9*10" and cell(doc, "G5").String == ""
    tools.ok("calc_structure", action="clear", range="G9:H9")
    tools.ok("calc_structure", action="name_range", range="C2:C4", name="Kusy")
    assert tools.ok("calc_read", range="Kusy")["rows"] == [[3], [1], [2]]
    tools.ok("calc_structure", action="remove_name", name="Kusy")


def test_big_deletes_need_the_destructive_tool(doc, tools):
    cell(doc, "A1:A600").setDataArray(tuple((1.0,) for _ in range(600)))
    for action, rng in (("clear", "A1:A600"), ("delete_rows", "1:600"), ("delete_columns", "A:A")):
        assert "calc_destructive" in tools.fail("calc_structure", action=action, range=rng)
    tools.ok("calc_destructive", action="clear", range="A1:A600")
    assert cell(doc, "A600").String == ""
    v = tools.ok("calc_history")["changes"][0]
    assert v["version_before"] != v["version_after"]


def test_failed_step_leaves_nothing(doc, tools):
    cell(doc, "A1:B2").setDataArray((("a", 1.0), ("b", 2.0)))
    before = titles(doc)
    tools.fail("calc_structure", action="add_table_rows", name="Není", rows=[[1]])
    tools.fail("calc_structure", action="sort", range="A1:B2", by=["Neznámý"])
    assert titles(doc) == before


def test_structure_waits_while_typing(doc, tools, user):
    user.start_typing(doc, "D5", "12")
    assert "rozepsaný" in tools.fail("calc_structure", action="insert_rows", range="1:1")
    tools.ok("calc_format", range="A1", format={"bold": True})
    user.type("34\n")
    assert cell(doc, "D5").String == "1234"


def test_show(doc, tools):
    doc.Sheets.insertNewByName("Druhý", 1)
    tools.ok("calc_show", range="Druhý!C200:D201")
    c = doc.CurrentController
    assert c.ActiveSheet.Name == "Druhý" and c.FirstVisibleRow > 100
    assert sheets.selection(doc) == [sheets.Area(1, 2, 199, 3, 200)]


# ---------------------------------------------------------------- files

@pytest.fixture
def folder(tmp_path, config):
    f = tmp_path / "povolená"
    f.mkdir()
    config(f'slozky = ["{f}"]\n')
    return f


def test_files(doc, tools, folder, link):
    cell(doc, "A1:B1").setDataArray((("žluťoučký", 1.5),))
    tools.ok("calc_file", action="save_copy", path="kopie.ods")
    assert (folder / "kopie.ods").exists() and not doc.URL
    assert "warning" in tools.ok("calc_file", action="save_copy", path="kopie.xlsx")
    tools.ok("calc_file", action="export", path=str(folder / "a.pdf"), range="A1:B1")
    assert (folder / "a.pdf").read_bytes().startswith(b"%PDF")
    if sys.platform != "win32":                  # no pdftotext there
        assert "žluťoučký" in subprocess.run(["pdftotext", str(folder / "a.pdf"), "-"], capture_output=True, text=True).stdout
    p = tools.ok("calc_file", action="export", path="a.csv")["exported"]
    assert "žluťoučký" in open(p, encoding="utf-8").read()
    assert "nepřepisuji" in tools.fail("calc_file", action="save_copy", path="kopie.ods")


def test_open_only_once_and_save_original(doc, tools, folder, link):
    tools.ok("calc_file", action="save_copy", path="b.ods")
    try:
        assert "opened" in tools.ok("calc_file", action="open", path="b.ods")
        assert "already_open" in tools.ok("calc_file", action="open", path="b.ods")
        d = [x for x in sheets.open_docs(link) if x.URL.endswith("b.ods")]
        assert len(d) == 1
        tools.ok("calc_write", range="A1", values=[["nové"]], workbook="b.ods")
        assert d[0].isModified()                                     # nothing is saved on its own
        r = tools.ok("calc_destructive", action="save", workbook="b.ods")
        assert not d[0].isModified() and r["version"]
    finally:
        for x in sheets.open_docs(link):
            if x.URL.endswith("b.ods"):
                x.CurrentController.Frame.ContainerWindow.setVisible(False)


def test_folders_are_a_fence(doc, tools, folder, tmp_path, monkeypatch):
    from calc_mcp import config, confirm
    (folder / "ven").symlink_to(tmp_path)
    data, asked = config.data_dir(), []
    monkeypatch.setattr(confirm, "ask", lambda q, r: bool(asked.append(q)))
    monkeypatch.setattr(confirm, "ask_folder", lambda q, scope: asked.append(q) or "")
    for p in ("/etc/x.ods", str(tmp_path / "x.ods"), str(folder / ".." / "x.ods"), str(folder / "ven" / "x.ods"), "~/x.ods"):
        assert "nepovolil" in tools.fail("calc_file", action="save_copy", path=p), p
    assert len(asked) == 5 and all(str(tmp_path / "x.ods") in q for q in asked[1:4])      # the window shows the real place
    assert "historií" in tools.fail("calc_file", action="save_copy", path=str(data / "history" / "x.ods")) and len(asked) == 5
    assert "druh souboru" in tools.fail("calc_file", action="save_copy", path="x.sh")
    assert "druh souboru" in tools.fail("calc_file", action="open", path="x.py")


def test_history_folder_stays_closed_even_if_allowed(doc, tools, config):
    from calc_mcp import config as cfg
    config(f'slozky = ["{cfg.data_dir().parent}"]\n')
    assert "historií" in tools.fail("calc_file", action="save_copy", path=str(cfg.data_dir() / "history" / "x.ods"))


# ---------------------------------------------------------------- privacy again, through these tools

PRIVATE = '[[soukromi]]\nsesit="*{0}"\nskryte=["Osobní"]\n[[soukromi.procenta]]\nbunky="Obchody[Zisk]"\nzaklad="Účet!B1"\n'


@pytest.fixture
def private(doc, config, tmp_path):
    s = doc.Sheets
    s.getByIndex(0).Name = "Obchody"
    for i, n in enumerate(("Účet", "Osobní", "Volný"), 1):
        s.insertNewByName(n, i)
    cell(doc, "A1:B3").setDataArray((("Trh", "Zisk"), ("BTC", 1218.0), ("ETH", -365.0)))
    cell(doc, "A1:B1", 1).setDataArray((("Zůstatek", 48731.0),))
    cell(doc, "A1", 2).Value = 77123
    config(f'slozky = ["{tmp_path}"]\n' + PRIVATE.format(""))
    return doc


def leak(text):
    return [s for s in ("48731", "1218", "365", "77123") if s in text]


def test_no_way_around_by_structure(private, tools):
    doc = private
    tries = [dict(action="copy_sheet", name="Osobní", new_name="X"), dict(action="copy_sheet", name="Účet", new_name="X"),
             dict(action="rename_sheet", name="Osobní", new_name="X"), dict(action="copy", range="Obchody!B1:B3", to="Volný!A1"),
             dict(action="move", range="Obchody!B1:B3", to="Volný!A1"), dict(action="move", range="Obchody!A1:B1", to="Volný!A1"),
             dict(action="insert_rows", range="Účet!1:1"), dict(action="insert_columns", range="Účet!A:A"),
             dict(action="delete_rows", range="Obchody!1:1"), dict(action="delete_columns", range="Obchody!B:B"),
             dict(action="filter", range="Obchody!A1:B3", criteria=[{"column": "Zisk", "when": ">", "value": 1000}]),
             dict(action="sort", range="Obchody!A1:B3", by=["Zisk"]), dict(action="copy", range="Volný!A1", to="Účet!B1"),
             dict(action="clear", range="Účet!B1"), dict(action="clear", range="Obchody!B1:B1")]
    for a in tries:
        text = tools.fail("calc_structure", **a)
        assert not leak(text), a
        assert (doc.Sheets.ElementNames, cell(doc, "B1", 1).Value) == (("Obchody", "Účet", "Osobní", "Volný"), 48731), a
    tools.fail("calc_destructive", action="delete_sheet", range="Osobní")
    assert "Osobní" in doc.Sheets.ElementNames
    # ordinary work on the sheet with percents goes on
    tools.ok("calc_structure", action="insert_rows", range="Obchody!3:3")
    tools.ok("calc_structure", action="sort", range="Obchody!A1:B4", by=["Trh"])
    assert not leak(tools("calc_read", range="Obchody").content[0].text)


def test_private_contents_do_not_leave_in_files(private, tools, config, tmp_path):
    for a in (dict(action="export", path="x.pdf"), dict(action="export", path="x.csv")):
        assert "soukromí" in tools.fail("calc_file", **a) or "skryté" in tools.fail("calc_file", **a)
    config(f'slozky = ["{tmp_path}"]\n' + PRIVATE.format("Bez názvu*"))
    assert "skryté" in tools.fail("calc_file", action="save_copy", path="jinak.ods")
    assert not list(tmp_path.glob("*.*"))


def test_old_version_keeps_the_rules(private, tools, link):
    tools.ok("calc_write", range="Volný!A1", values=[[1]])
    v = tools.ok("calc_history", action="versions")["versions"][0]
    tools.ok("calc_restore", version=v, open_copy=True)
    new = [d for d in sheets.open_docs(link) if d.RuntimeUID != private.RuntimeUID]
    try:
        r = tools("calc_status").content[0].text
        assert len(new) == 1 and not leak(r) and r.count("private_sheets") == 2
    finally:
        new[0].CurrentController.Frame.ContainerWindow.setVisible(False)


def test_relative_formulas_count_from_the_first_cell(doc, tools, link):
    """The first real use coloured the row below the right one."""
    import io
    import zipfile
    tools.ok("calc_write", range="F1", values=[["Tržba"], [5], [1], [9]])
    tools.ok("calc_show", range="H9")
    tools.ok("calc_format", range="F2:F4", conditional=[{"when": "formula", "value": "$F2>4", "format": {"color": "#C00000"}}],
             validation={"kind": "decimal", "when": "<", "value": "$F2+1"})
    data = zipfile.ZipFile(io.BytesIO(sheets.dump(link, doc))).read("content.xml").decode()
    assert re.search(r'calcext:condition [^>]*value="formula-is\(\[\.\$F2\]&gt;4\)"[^>]*base-cell-address="List1\.F2"', data)
    v = re.search(r"<table:content-validation [^>]*>", data)[0]
    assert "[.$F2]+1" in v and 'base-cell-address="List1.F2"' in v


# ---------------------------------------------------------------- second review

def test_bulk_write_keeps_prepared_looks(doc, tools):
    import uno
    v = cell(doc, "B2:B2000").Validation
    v.Type = uno.Enum("com.sun.star.sheet.ValidationType", "WHOLE")
    v.setFormula1("0")
    cell(doc, "B2:B2000").Validation = v
    cell(doc, "C2:C2000").CharPosture = uno.Enum("com.sun.star.awt.FontSlant", "ITALIC")
    cell(doc, "D2:D2000").IsTextWrapped = True
    cell(doc, "E2:E2000").CellStyle = "Good"
    for col in "BCDE":
        tools.ok("calc_write", range=f"{col}2", values=[[i] for i in range(1, 1000)])
    assert cell(doc, "B500").Validation.Type.value == "WHOLE" and cell(doc, "C500").CharPosture.value == "ITALIC"
    assert cell(doc, "D500").IsTextWrapped and cell(doc, "E500").CellStyle == "Good"
    from calc_mcp import write
    assert write._clean(cell(doc, "H1:H2000"))                     # the quick way is still taken elsewhere


def test_dates_beyond_the_calendar(doc, tools):
    cell(doc, "A1").Value = 20261223
    cell(doc, "A2").Value = -9e7
    cell(doc, "A3").Value = 46379
    tools.ok("calc_format", range="A1:A3", format={"number_format": "YYYY-MM-DD"})
    doc.CurrentController.select(cell(doc, "A1:A3"))
    assert tools.ok("calc_read", range="A1:A3")["rows"] == [[20261223], [-90000000], ["2026-12-23"]]
    tools.ok("calc_status")
    tools.ok("calc_find", query="2026")
    assert tools.ok("calc_write", range="A1", values=[[1]])["before"] == [[20261223]]


def test_dates_and_texts_in_rules(doc, tools):
    tools.ok("calc_format", range="A1:A5", validation={"kind": "date", "when": "between", "value": "2026-12-01", "value2": "=B1+1"})
    v = cell(doc, "A1").Validation
    assert v.getFormula1().replace(",", ";") == "DATE(2026;12;1)" and v.getFormula2() == "B1+1"
    tools.ok("calc_format", range="A1:A5", validation={"kind": "time", "when": ">", "value": "08:30"})
    assert cell(doc, "A1").Validation.getFormula1().replace(",", ";") == "TIME(8;30;0)"
    for bad in ("1.12.2026", "12/01/2026", "2026-13-01", "zítra"):
        tools.fail("calc_format", range="A1:A5", validation={"kind": "date", "when": ">=", "value": bad})
    cell(doc, "D1:D3").setDataArray((("BTC",), ("ETH",), (46400.0,)))

    def first(value, when="="):
        tools.ok("calc_format", range="D1:D3", conditional=[{"when": when, "value": value, "format": {"bold": True}}])
        return cell(doc, "D1:D3").ConditionalFormat.getByIndex(0).Formula1.replace(",", ";")
    assert first("BTC") == '"BTC"' and first("Na cestě") == '"Na cestě"' and first('"BTC"') == '"BTC"'
    assert first("2026-12-01", ">") == "DATE(2026;12;1)" and first("0") == "0" and first("-1.5") == "-1.5"
    assert first("$E$1") == "$E$1" and first("=E1*2") == "E1*2" and first(5) == "5" and first("TRUE").startswith("TRUE")
    from com.sun.star.table import CellAddress
    doc.NamedRanges.addNewByName("Mez", "$List1.$F$1", CellAddress(), 0)
    assert first("Mez") == "Mez"
    tools.fail("calc_format", range="D1:D3", conditional=[{"when": "=", "value": "BTC-USD", "format": {"bold": True}}])


@pytest.mark.parametrize("text, wanted", [
    ("10,5;20,25;30,75;0,1\n1,5;2,25;3,75;4,1\n", [10.5, 20.25, 30.75, 0.1]),
    ("a,b;c,d\n1,2;3,4\n", ["a,b", "c,d"]),
    ('jméno,"popis; dlouhý",c,d\n"x; y",2,3,4\n', ["jméno", "popis; dlouhý", "c", "d"]),
    ("a\tb,c\td\te\n1\t2\t3\t4\n", ["a", "b,c", "d", "e"])])
def test_csv_separator(doc, tools, folder, link, text, wanted):
    (folder / "x.csv").write_text(text, "utf-8")
    r = tools.ok("calc_file", action="open", path="x.csv")
    d = next(x for x in sheets.open_docs(link) if sheets.doc_name(x) == r["opened"])
    try:
        assert tools.ok("calc_read", workbook=r["opened"], range="A1:D1")["rows"] == [wanted]
    finally:
        link.main(lambda: d.close(True))


def test_csv_export_of_a_range_and_no_overwriting(doc, tools, folder):
    cell(doc, "A1:C3").setDataArray((("a", "x;y", "tajné"), (1.5, 'řekl "ne"', "tajné"), ("dva\nřádky", 3.0, "tajné")))
    old = folder / "report-List1.csv"
    old.write_text("ručně upravené", "utf-8")
    r = tools.ok("calc_file", action="export", path="report.csv", range="List1!A1:B3")
    assert old.read_text("utf-8") == "ručně upravené" and r["exported"] == str(folder / "report.csv")
    import csv
    with open(folder / "report.csv", encoding="utf-8", newline="") as f:
        assert list(csv.reader(f, delimiter=";")) == [["a", "x;y"], ["1,5", 'řekl "ne"'], ["dva\nřádky", "3"]]
    tools.ok("calc_file", action="export", path="b.csv", range="List1!B2:B2")
    assert (folder / "b.csv").read_text("utf-8") == '"řekl ""ne"""\n'
    tools.ok("calc_file", action="export", path="cely.csv")
    assert (folder / "cely.csv").read_text("utf-8").count("tajné") == 3
    assert "nepřepisuji" in tools.fail("calc_file", action="export", path="report.csv")
    assert sorted(x.name for x in folder.iterdir()) == ["b.csv", "cely.csv", "report-List1.csv", "report.csv"]
