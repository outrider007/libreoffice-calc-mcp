"""What docs/POKRYTI.md promises for calc_command and calc_uno."""
import pytest

DATA = [["Trh", "Zisk"], ["btc", 1], ["eth", 2], ["sol", 3]]


@pytest.fixture
def sheet(doc, tools):
    tools.ok("calc_write", range="A1", values=DATA)
    return doc.Sheets.getByIndex(0)


@pytest.mark.parametrize("command, where, args, check", [
    ("ChangeCaseToUpper", "A2:A4", {}, lambda s: s.getCellRangeByName("A2").String == "BTC"),
    ("DefinePrintArea", "A1:B4", {}, lambda s: len(s.getPrintAreas()) == 1),
    ("InsertRowBreak", "A3", {}, lambda s: s.Rows.getByIndex(2).IsStartOfNewPage),
    ("TabBgColor", "A1", {"TabBgColor": 255}, lambda s: s.TabColor == 255),
    ("DataFilterAutoFilter", "A1:B4", {}, lambda s: True),
    ("InsertCellsDown", "A2:A2", {}, lambda s: s.getCellRangeByName("A3").String == "btc" and s.getCellRangeByName("B2").Value == 1),
    ("DeleteCell", "A2:A2", {"Flags": "U"}, lambda s: s.getCellRangeByName("A2").String == "eth" and s.getCellRangeByName("B2").Value == 1),
    ("ShowPrecedents", "D1", {}, lambda s: s.DrawPage.Count > 0),
    ("CalculateHard", "A1", {}, lambda s: True),
])
def test_command(sheet, tools, command, where, args, check):
    if command == "ShowPrecedents":
        tools.ok("calc_write", range="D1", values=[["=SUM(B2:B4)"]])
    before = sheet.getCellRangeByName("A1:D5").getDataArray()
    tools.ok("calc_command", command=command, range=where, args=args)
    assert check(sheet)
    assert command not in ("DataFilterAutoFilter", "CalculateHard") or sheet.getCellRangeByName("A1:D5").getDataArray() == before


def test_uno_page_and_cell_style(sheet, doc, tools):
    page = [{"on": "$doc", "get": "StyleFamilies", "as": "f"}, {"on": "$f", "call": "getByName", "args": ["PageStyles"], "as": "p"},
            {"on": "$sheet", "get": "PageStyle", "as": "n"}, {"on": "$p", "call": "getByName", "args": ["$n"], "as": "s"}]
    tools.ok("calc_uno", steps=page + [{"on": "$s", "set": "IsLandscape", "value": True}, {"on": "$s", "set": "HeaderIsOn", "value": True},
             {"on": "$s", "get": "RightPageHeaderContent", "as": "h"}, {"on": "$h", "get": "CenterText", "as": "t"},
             {"on": "$t", "call": "setString", "args": ["Přehled"]}, {"on": "$s", "set": "RightPageHeaderContent", "value": "$h"}])
    style = doc.StyleFamilies.getByName("PageStyles").getByName(sheet.PageStyle)
    assert style.IsLandscape and style.RightPageHeaderContent.CenterText.String == "Přehled"
    tools.ok("calc_uno", steps=[
        {"on": "$doc", "get": "StyleFamilies", "as": "f"}, {"on": "$f", "call": "getByName", "args": ["CellStyles"], "as": "c"},
        {"on": "$doc", "call": "createInstance", "args": ["com.sun.star.style.CellStyle"], "as": "s"},
        {"on": "$c", "call": "insertByName", "args": ["Moje", "$s"]}, {"on": "$s", "set": "CellBackColor", "value": 255}])
    tools.ok("calc_format", range="A1", format={"style": "Moje"})
    assert sheet.getCellRangeByName("A1").CellBackColor == 255


@pytest.mark.parametrize("steps", [
    [{"on": "$sheet", "get": "Rows", "as": "r"}, {"on": "$r", "call": "removeByIndex", "args": [0, 700]}],
    [{"on": "$range", "call": "clearContents", "args": [1023]}],
    [{"on": "$range", "call": "fillAuto", "args": [{"enum": ["com.sun.star.sheet.FillDirection", "TO_RIGHT"]}, 1]}]])
def test_uno_cannot_wipe_a_lot(doc, tools, steps):
    s = doc.Sheets.getByIndex(0)
    rows = tuple((float(i), f"x{i}") for i in range(700))
    s.getCellRangeByName("A1:B700").setDataArray(rows)
    assert "calc_destructive" in tools.fail("calc_uno", range="A1:B700", steps=steps)
    assert s.getCellRangeByName("A1:B700").getDataArray() == rows
    tools.ok("calc_uno", range="A1:B3", steps=[{"on": "$range", "call": "clearContents", "args": [1023]}])
    tools.ok("calc_uno", steps=[{"on": "$sheet", "get": "Rows", "as": "r"}, {"on": "$r", "call": "insertByIndex", "args": [0, 3]}])
    assert s.getCellRangeByName("B8").String == "x4"
