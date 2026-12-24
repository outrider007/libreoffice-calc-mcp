"""Milestone 0: selection, writing next to the typing user, undo, picture."""
import time

from calc_mcp import cells, sheets


def cell(doc, a, sheet=0):
    return doc.Sheets.getByIndex(sheet).getCellRangeByName(a)


def test_selection_line(doc, tools):
    cell(doc, "A1:B2").setDataArray((("Leden", 1200.0), ("Únor", 950.0)))
    doc.CurrentController.select(cell(doc, "A1:B2"))
    s = tools.ok("calc_status")["workbooks"][0]
    assert s[cells.LINE_KEY] == "Vybráno: List1!A1:B2 (Leden | 1200; Únor | 950)"


def test_write_while_user_types(doc, tools, user):
    user.start_typing(doc, "D5", "12")
    r = tools.ok("calc_write", range="A1", values=[["Součet", 5], ["001", "=B1*2"]])
    assert r["changed"] == "List1!A1:B2" and r["after"] == [["Součet", 5], ["001", 10]]
    assert tools.ok("calc_status")["workbooks"][0]["user_is_typing_in"] == "List1!D5"
    user.type("34\n")
    assert cell(doc, "D5").String == "1234"
    assert sheets.selection(doc)[0] == sheets.Area(0, 3, 4, 3, 4)      # Enter stays inside a marked range


def test_write_into_the_cell_being_typed_is_refused(doc, tools, user):
    user.start_typing(doc, "D5", "12")
    assert "rozepsaný" in tools.fail("calc_write", range="D4:D6", values=[[1], [2], [3]])
    user.type("\n")
    assert cell(doc, "D5").String == "12" and cell(doc, "D4").String == ""


def test_one_write_is_one_ctrl_z(doc, tools, user):
    tools.ok("calc_write", range="A1", values=[["a", 1], ["b", 2]], label="tabulka")
    assert doc.UndoManager.getAllUndoActionTitles() == ("Claude: tabulka",)
    doc.CurrentController.Frame.ComponentWindow.setFocus()
    time.sleep(0.2)
    user.type("<ctrl>+z")
    assert cell(doc, "A1").String == "" and cell(doc, "B2").String == ""


def test_view_and_clipboard_stay(doc, tools, link):
    doc.Sheets.insertNewByName("Druhý", 1)
    c = doc.CurrentController
    c.select(cell(doc, "C40"))
    c.setFirstVisibleRow(30)
    clip = link.create("com.sun.star.datatransfer.clipboard.SystemClipboard")
    before = clip.getContents()
    tools.ok("calc_write", range="Druhý!A1", values=[[i, f"ř{i}"] for i in range(1000)])   # the bulk path
    assert cell(doc, "B1000", 1).String == "ř999"
    assert (c.ActiveSheet.Name, sheets.selection(doc), c.FirstVisibleRow) == ("List1", [sheets.Area(0, 2, 39, 2, 39)], 30)
    assert (clip.getContents() is None) == (before is None)


def test_types(doc, tools):
    r = tools.ok("calc_write", range="A1", values=[["001", "2026-12-23", "'2026-12-23", "Příliš žluťoučký kůň", True, 1.5]])
    assert r["after"][0][:4] == ["001", "2026-12-23", "2026-12-23", "Příliš žluťoučký kůň"]
    assert cell(doc, "A1").Type.value == "TEXT" and cell(doc, "C1").Type.value == "TEXT"
    assert cell(doc, "B1").Type.value == "VALUE" and "2026" in cell(doc, "B1").String or "26" in cell(doc, "B1").String
    assert "not_as_written" not in r


def test_formula_errors_are_reported(doc, tools):
    r = tools.ok("calc_write", range="A1", values=[["=1/0"], ["=NOSUCH(1)"], ["=SUM(1;2)"]])
    assert set(r["formula_errors"]) == {"A1", "A2"}


def test_expected(doc, tools):
    tools.ok("calc_write", range="A1", values=[[1]])
    assert "mezitím" in tools.fail("calc_write", range="A1", values=[[2]], expected=[[7]])
    assert cell(doc, "A1").Value == 1
    tools.ok("calc_write", range="A1", values=[[2]], expected=[[1]])


def test_ten_thousand(doc, tools):
    t = time.time()
    r = tools.ok("calc_write", range="A1", values=[[i, f"řádek {i}", "001", i / 7] for i in range(2500)])
    assert r["cells"] == 10000 and "not_as_written" not in r
    assert time.time() - t < 5
    assert cell(doc, "C2500").String == "001" and cell(doc, "C2500").Type.value == "TEXT"
    doc.UndoManager.undo()
    assert cell(doc, "B2500").String == "" and cell(doc, "A1").String == ""


def test_big_write_while_typing(doc, tools, user):
    user.start_typing(doc, "H5", "12")
    tools.ok("calc_write", range="A1", values=[[i, i] for i in range(1000)])
    user.type("34\n")
    assert cell(doc, "H5").String == "1234" and cell(doc, "B1000").Value == 999


def test_overwriting_a_lot_is_refused(doc, tools):
    cell(doc, "A1:A600").setDataArray(tuple((1.0,) for _ in range(600)))
    assert "calc_destructive" in tools.fail("calc_write", range="A1", values=[[2]] * 600)


def test_formulas_reaching_outside(doc, tools):
    for f in ('=WEBSERVICE("http://x")', '=DDE("a";"b";"c")', "='file:///etc/passwd'#$List1.A1", "=_xlfn.WEBSERVICE(A1)"):
        assert "allow_external" in tools.fail("calc_write", range="A1", values=[[f]]), f
    assert cell(doc, "A1").Formula == ""


def test_snapshot(doc, tools):
    cell(doc, "A1:B2").setDataArray((("Leden", 1200.0), ("Únor", 950.0)))
    r = tools("calc_snapshot")
    assert not r.is_error and r.content[1].type == "image" and r.content[1].mime_type == "image/png"
    assert not doc.CurrentController.ActiveSheet.getPrintAreas()


def test_two_workbooks_need_a_name(doc, tools, link):
    other = link.desktop.loadComponentFromURL("private:factory/scalc", "_blank", 0, ())
    try:
        time.sleep(0.5)
        assert "který sešit" in tools.fail("calc_write", range="A1", values=[[1]])
        # reading takes the one in front, and says which it was
        for d in (doc, other, doc):
            link.main(lambda: d.CurrentController.Frame.ContainerWindow.toFront())
            time.sleep(0.5)
            assert tools.ok("calc_read", range="selection")["workbook"] == d.Title
            first = tools.ok("calc_status")["workbooks"][0]
            assert first["name"] == d.Title and first["in_front"]
        tools.ok("calc_write", range="A1", values=[[1]], workbook=other.Title)
        assert other.Sheets.getByIndex(0).getCellRangeByName("A1").Value == 1
    finally:
        other.close(True)


def test_status_and_snapshot_do_not_disturb_typing(doc, tools, user):
    user.start_typing(doc, "H5", "12")
    tools.ok("calc_status")
    assert not tools("calc_snapshot", range="A1:C5").is_error
    user.type("34\n")
    assert cell(doc, "H5").String == "1234"
