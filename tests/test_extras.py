"""What people expect from a spreadsheet and the usual tools leave out: scales, bars, printing, replacing, goal seek."""
import pytest
import uno

from calc_mcp import sheets
from calc_mcp.bridge import pv


def fill(doc, rng, rows):
    doc.Sheets.getByIndex(0).getCellRangeByName(rng).setDataArray(tuple(map(tuple, rows)))


def kinds(doc, sheet=0):
    return [[f.getByIndex(i).Type for i in range(f.Count)] for f in doc.Sheets.getByIndex(sheet).ConditionalFormats.ConditionalFormats]


def test_scale_and_bars(doc, tools, link, tmp_path):
    fill(doc, "A1:B10", [(i, i) for i in range(1, 11)])
    sheet = doc.Sheets.getByIndex(0)
    tools.ok("calc_format", range="A1:A10", conditional=[{"scale": ["#FF0000", "#FFFF00", "#00FF00"]}])
    tools.ok("calc_format", range="B1:B10", conditional=[{"bars": "#638EC6"}, {"when": ">", "value": "9", "format": {"bold": True}}])
    assert kinds(doc) == [[0] * 21, [0, 2]]
    png = tools("calc_snapshot", range="A1:B10").content[1].data
    assert len(png) > 1000
    for name, flt in (("a.ods", "calc8"), ("a.xlsx", "Calc MS Excel 2007 XML")):
        f = tmp_path / name
        link.main(lambda: doc.storeToURL(f.as_uri(), (pv("FilterName", flt),)))
        d = sheets.load(link, f.as_uri(), pv("Hidden", True))
        try:
            assert sorted(kinds(d)) == [[0] * 21, [0, 2]]
        finally:
            link.main(lambda: d.close(True))
    u = doc.UndoManager
    for _ in range(2):
        link.main(u.undo), link.main(u.undo)
        assert kinds(doc) == []
        link.main(u.redo), link.main(u.redo)
        assert kinds(doc)[0] == [0] * 21                    # the bars do not come back, a harmless rule does
    tools.ok("calc_format", range="A1:A10", conditional=[])
    assert "padá" in tools.fail("calc_format", range="A1:A10", conditional=[{"icons": "arrows"}])
    for bad in ([{"scale": ["#FF0000"]}], [{"bars": "red"}], [{"scale": "x"}], [{"bars": "#000000"}, {"bars": "#000000"}]):
        tools.fail("calc_format", range="A1:A10", conditional=bad)
    assert "10000" in tools.fail("calc_format", range="A1:B9000", conditional=[{"scale": ["#FF0000", "#00FF00"]}])
    assert sheet.getCellRangeByName("A1").Value == 1


def test_page_setup(doc, tools):
    sheet = doc.Sheets.getByIndex(0)
    style = doc.StyleFamilies.getByName("PageStyles").getByName(sheet.PageStyle)
    r = tools.ok("calc_format", range="A1:D20", page={"landscape": True, "fit_width": 1, "header": "Přehled", "footer": "{page} / {pages}",
                                                      "margins": 10, "gridlines": True, "repeat_rows": 1, "print_range": True})
    assert style.IsLandscape and style.Width > style.Height and (style.ScaleToPagesX, style.ScaleToPagesY) == (1, 0)
    assert style.RightPageHeaderContent.CenterText.getString() == "Přehled" and style.LeftMargin == 1000 and style.PrintGrid
    assert " / " in style.RightPageFooterContent.CenterText.getString()
    assert len(sheet.PrintAreas) == 1 and sheet.PrintTitleRows and r["page_before"]["IsLandscape"] is False and "Ctrl+Z" in r["note"]
    tools.ok("calc_format", range="A1", page={"landscape": False, "header": "", "footer": "", "print_range": False, "repeat_rows": 0, "gridlines": False})
    assert not style.IsLandscape and style.Width < style.Height and not style.HeaderIsOn and not sheet.PrintAreas and not sheet.PrintTitleRows
    for bad in ({"nic": 1}, {"landscape": "ano"}, {"margins": -5}, {"fit_width": 2.5}):
        tools.fail("calc_format", range="A1", page=bad)


def test_replace(doc, tools, config):
    fill(doc, "A1:C3", [("Praha 1", 1.0, "x"), ("001 Praha", "praha", "2026-01-01 a"), ("Brno", "Praha", "a")])
    s = doc.Sheets.getByIndex(0)
    s.getCellRangeByName("D1").Formula = '="Praha"'
    r = tools.ok("calc_write", range="List1", replace={"Praha": "Brno", "Brno": "Praha", " a": ""})
    assert r["replaced_cells"] == 5 and "not_as_written" not in r
    assert [c.String for c in map(s.getCellRangeByName, ("A1", "A2", "A3", "B2", "B3", "C2"))] == [
        "Brno 1", "001 Brno", "Praha", "praha", "Brno", "2026-01-01"]
    assert s.getCellRangeByName("C2").Type.value == "TEXT" and s.getCellRangeByName("D1").String == "Praha"
    tools.ok("calc_undo")
    assert s.getCellRangeByName("A3").String == "Brno" and s.getCellRangeByName("C2").String == "2026-01-01 a"
    assert tools.ok("calc_write", range="A1:C3", replace={"není": "x"})["replaced_cells"] == 0
    tools.fail("calc_write", range="A1", values=[[1]], replace={"a": "b"})
    tools.fail("calc_write", range="A1")
    config('[[privacy]]\nworkbook = "*"\nhidden = ["List1!A1:A3"]\n')
    r = tools.ok("calc_write", range="List1!A1:C3", replace={"Praha": "Y"})
    assert r["cells"] == ["B3"] and "A1" not in str(r["changed"]) and s.getCellRangeByName("A1").String == "Praha 1"


@pytest.mark.parametrize("target", [103, 12.25, -5])
def test_goal_seek(doc, tools, target):
    s = doc.Sheets.getByIndex(0)
    s.getCellRangeByName("A1").Value = 4
    s.getCellRangeByName("B1").Formula = "=A1*3+1"
    steps = doc.UndoManager.getAllUndoActionTitles()
    r = tools.ok("calc_goal_seek", formula_cell="B1", target=target, changing_cell="A1")
    assert r["found"] and abs(r["needed"] * 3 + 1 - target) < 1e-6 and r["now"] == 4
    assert s.getCellRangeByName("A1").Value == 4 and doc.UndoManager.getAllUndoActionTitles() == steps


def test_goal_seek_refusals(doc, tools, config):
    s = doc.Sheets.getByIndex(0)
    s.getCellRangeByName("A1").Value = 4
    s.getCellRangeByName("B1").Formula = "=A1*A1+C1"
    s.getCellRangeByName("C1").Value = 987
    assert tools.ok("calc_goal_seek", formula_cell="B1", target=-3, changing_cell="A1")["found"] is False
    tools.fail("calc_goal_seek", formula_cell="A1", target=1, changing_cell="C1")
    tools.fail("calc_goal_seek", formula_cell="B1", target=1, changing_cell="A1:A2")
    config('[[privacy]]\nworkbook = "*"\nhidden = ["List1!C1"]\n')
    text = tools.fail("calc_goal_seek", formula_cell="B1", target=1000, changing_cell="A1")      # B1 depends on the hidden C1
    assert "987" not in text


def test_more_file_types(doc, tools, config, tmp_path, link):
    config(f'folders = ["{tmp_path}"]\n')
    (tmp_path / "a.tsv").write_text("jméno\tpočet\nřeka\t5\n", "utf-8")
    link.main(lambda: doc.storeToURL((tmp_path / "b.fods").as_uri(), (pv("FilterName", "OpenDocument Spreadsheet Flat XML"),)))
    for name, wanted in (("a.tsv", [["řeka", 5]]), ("b.fods", None)):
        r = tools.ok("calc_file", action="open", path=name)
        if wanted:
            assert tools.ok("calc_read", workbook=r["opened"], range="A2:B2")["rows"] == wanted
        d = next(x for x in sheets.open_docs(link) if sheets.doc_name(x) == r["opened"])
        link.main(lambda: d.close(True))


REAL = """<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:calcext="urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0"
 office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.spreadsheet"><office:body><office:spreadsheet><table:table table:name="List1">
 <table:table-row><table:table-cell office:value-type="float" office:value="5"><text:p>5</text:p></table:table-cell></table:table-row>
 <calcext:conditional-formats>
 <calcext:conditional-format calcext:target-range-address="List1.A1:List1.A9"><calcext:color-scale>
  <calcext:color-scale-entry calcext:value="0" calcext:type="minimum" calcext:color="#ff0000"/>
  <calcext:color-scale-entry calcext:value="0" calcext:type="maximum" calcext:color="#00ff00"/></calcext:color-scale></calcext:conditional-format>
 <calcext:conditional-format calcext:target-range-address="List1.B1:List1.B9"><calcext:data-bar calcext:positive-color="#0000ff">
  <calcext:formatting-entry calcext:value="0" calcext:type="auto-minimum"/><calcext:formatting-entry calcext:value="0" calcext:type="auto-maximum"/>
 </calcext:data-bar></calcext:conditional-format>
 <calcext:conditional-format calcext:target-range-address="List1.C1:List1.C9"><calcext:icon-set calcext:icon-set-type="3Arrows">
  <calcext:formatting-entry calcext:value="0" calcext:type="percent"/><calcext:formatting-entry calcext:value="33" calcext:type="percent"/>
  <calcext:formatting-entry calcext:value="66" calcext:type="percent"/></calcext:icon-set></calcext:conditional-format>
 </calcext:conditional-formats></table:table></office:spreadsheet></office:body></office:document>"""


def test_conditional_formatting_is_read_back(doc, tools, config, link, tmp_path):
    fill(doc, "A1:D10", [(i, i, i, i) for i in range(1, 11)])
    r = tools.ok("calc_format", range="A1:A10", conditional=[{"scale": ["#FF0000", "#FFFF00", "#00FF00"]}])
    scale = r["conditional"][0]["rules"][0]["scale"]
    assert scale == ["#FF0000", "#FFFF00", "#00FF00"] and "calc_snapshot" in r["check"]
    tools.ok("calc_format", range="B1:B10", conditional=[{"bars": "#638EC6"}])
    tools.ok("calc_format", range="C1:C10", conditional=[{"when": "between", "value": "2", "value2": "4", "format": {"background": "#FFEB84", "bold": True}},
                                                        {"when": "formula", "value": "$D1>8", "format": {"color": "#C00000"}}])
    got = {x["cells"]: x["rules"] for x in tools.ok("calc_read", range="A1:D10", show="format")["conditional"]}
    assert got["A1:A10"] == [{"scale": scale, "shades": 21}] and {"bars": "#638EC6"} in got["B1:B10"]
    assert got["C1:C10"] == [{"when": "between", "value": "2", "value2": "4", "background": "#FFEB84", "bold": True},
                             {"when": "formula", "value": "$D1>8", "color": "#C00000"}]
    assert "conditional" not in tools.ok("calc_read", range="D1:D10", show="format")
    assert "conditional" not in tools.ok("calc_read", range="A1:D10")
    config('[[privacy]]\nworkbook = "*"\nhidden = ["List1!C1:C5"]\n')
    got = {x["cells"]: x["rules"] for x in tools.ok("calc_read", range="A1:D10", show="format")["conditional"]}
    assert [x.get("value") for x in got["C6;C7;C8;C9;C10"]] == ["•••", "•••"] and got["A1:A10"] == [{"scale": scale, "shades": 21}]


def test_conditional_formatting_from_the_menu(link, config, tmp_path):
    """Real scales and icons, which only a file or the user's own click can make."""
    from calc_mcp import read
    from calc_mcp.privacy import Shield
    from calc_mcp.sheets import Area
    f = tmp_path / "real.fods"
    f.write_text(REAL, "utf-8")
    d = sheets.load(link, f.as_uri(), pv("Hidden", True))
    try:
        got = read.conditional(d, Area(0, 0, 0, 5, 20), Shield(d, []))
        assert [(x["cells"], x["rules"]) for x in got] == [
            ("A1:A9", [{"scale": ["#FF0000", "#00FF00"]}]), ("B1:B9", [{"bars": "#0000FF"}]), ("C1:C9", [{"icons": 3}])]
    finally:
        link.main(lambda: d.close(True))


def test_conditional_formatting_of_whole_columns(doc, tools, config):
    import time
    config('[[privacy]]\nworkbook = "*"\nhidden = ["List1!A1:A3"]\n')
    fill(doc, "A1:B5", [(i, i) for i in range(1, 6)])
    rng = doc.Sheets.getByIndex(0).getCellRangeByName("A1:B1048576")
    cond = rng.ConditionalFormat
    cond.addNew((pv("Operator", uno.Enum("com.sun.star.sheet.ConditionOperator", "GREATER")), pv("Formula1", "777"), pv("StyleName", "Good")))
    rng.ConditionalFormat = cond
    start = time.monotonic()
    r = tools.ok("calc_read", range="A:B", show="format")
    assert time.monotonic() - start < 5 and "777" not in str(r["conditional"])
    assert "A1;" not in r["conditional"][0]["cells"] and r["conditional"][0]["rules"][0]["when"] == ">"


def test_selection_line_never_hides_that_it_is_cut(doc, tools):
    fill(doc, "B2:B8", [(v,) for v in (12, 45, 7, 88, 31, 64, 23)])
    s = doc.Sheets.getByIndex(0)

    def line(where):
        doc.CurrentController.select(s.getCellRangeByName(where))
        return tools.ok("calc_read", range="selection")["if_you_use_the_selection_begin_your_reply_with_this_line"]
    assert "64; … celkem 7 buněk)" in line("B2:B8")
    assert "celkem" not in line("B2:B7") and "…" not in line("B2:B7")
    assert "celkem 8 buněk" in line("A2:H2") and line("A1:H50").endswith("…)")
    s.getCellRangeByName("D1").String = "x" * 40
    assert "x" * 30 + "…" in line("D1")


def test_sizes_are_read(doc, tools, config):
    fill(doc, "A1:C5", [(1, 2, 3)] * 5)
    tools.ok("calc_format", range="A2:A3", row_height=15)
    tools.ok("calc_format", range="B1", column_width=40)
    r = tools.ok("calc_read", range="A1:C5", show="format")
    rows, cols = r["row_heights_mm"], r["column_widths_mm"]
    assert list(rows) == ["1", "2:3", "4:5"] and abs(rows["2:3"] - 15) < 0.1 and list(cols) == ["A", "B", "C"] and abs(cols["B"] - 40) < 0.1
    config('[[privacy]]\nworkbook = "*"\nhidden = ["List1!A1"]\n')
    assert "row_heights_mm" not in tools.ok("calc_read", range="A1:C5", show="format")


def test_note_icon_is_not_in_the_snapshot(doc, tools):
    fill(doc, "A1:B2", [(1, 2)] * 2)
    before = tools("calc_snapshot", range="A1:F12").content[1].data
    tools.ok("calc_object", action="create", kind="note", options={"at": "A1", "text": "x"})
    assert doc.Sheets.getByIndex(0).Annotations.Count == 1
    assert tools("calc_snapshot", range="A1:F12").content[1].data == before


def test_scale_comes_back_as_given(doc, tools):
    fill(doc, "A1:A10", [(v,) for v in (5, 7, 12, 23, 31, 45, 64, 72, 88, 96)])
    for given in (["#F8696B", "#FFEB84", "#63BE7B"], ["#FFFFFF", "#00AA00"]):
        r = tools.ok("calc_format", range="A1:A10", conditional=[{"scale": given}])
        assert r["conditional"][0]["rules"] == [{"scale": given, "shades": 21}]


def test_large_scale_has_fewer_shades(doc, tools):
    given = ["#F8696B", "#FFEB84", "#63BE7B"]
    for where, shades in (("A1:J100", 21), ("A1:J101", 11), ("A1:J301", 5), ("A1:J1000", 5)):
        fill(doc, "A1:J1", [tuple(range(10))])
        r = tools.ok("calc_format", range=where, conditional=[{"scale": given}])
        assert r["conditional"][0]["rules"] == [{"scale": given, "shades": shades}]
