import pathlib
import struct
import time
import zlib

import pytest

from calc_mcp import objects, sheets

DATA = [["Trh", "Měsíc", "Zisk"], ["BTC", "Leden", 100], ["ETH", "Leden", 50], ["BTC", "Únor", -30], ["ETH", "Únor", 80]]


def png(path, w=2400, h=1200):
    raw = b"".join(b"\0" + b"\x20\x80\xc0" * w for _ in range(h))
    part = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(raw)) + part(b"IEND", b""))


def state(doc):
    s = doc.Sheets.getByIndex(0)
    shapes = [x for x in objects._shapes(doc, 0) if objects._kind(x)]
    return s.Charts.Count, s.DataPilotTables.Count, len(shapes), s.Annotations.Count


@pytest.fixture
def data(doc, tools, config, tmp_path):
    config(f'folders = ["{tmp_path}"]\n')
    tools.ok("calc_write", range="A1", values=DATA)
    yield doc


def test_chart(data, tools, link):
    before = tools("calc_snapshot", range="A1:L20").content[1].data
    r = tools.ok("calc_object", action="create", kind="chart", options={
        "type": "line", "range": "B1:C5", "at": "E2", "title": "Zisky", "y_title": "Kč", "legend": "bottom", "colors": ["#C00000"]})
    c = data.Sheets.getByIndex(0).Charts.getByName(r["chart"])
    assert c.EmbeddedObject.Title.String == "Zisky" and c.EmbeddedObject.FirstDiagram.CoordinateSystems[0].ChartTypes[0].DataSeries[0].Color == 0xC00000
    assert tools("calc_snapshot", range="A1:L20").content[1].data != before
    import json
    for where in ("", r["chart"]):
        seen = tools("calc_snapshot", range=where)
        area = sheets.resolve(data, json.loads(seen.content[0].text)["range"], None)
        assert area.c1 > 6 and area.r1 > 10 and area.c0 == (4 if where else 0)
    tools.ok("calc_object", action="change", kind="chart", name=r["chart"], options={"type": "column", "stacked": "stacked", "title": "Jinak"})
    assert c.EmbeddedObject.Title.String == "Jinak" and "BarDiagram" in c.EmbeddedObject.Diagram.DiagramType
    assert tools.ok("calc_object", action="list")["charts"][0]["name"] == r["chart"]
    tools.ok("calc_object", action="delete", kind="chart", name=r["chart"])
    assert state(data)[0] == 0
    tools.ok("calc_undo")
    assert state(data)[0] == 1
    assert "Neznámé volby" in tools.fail("calc_object", action="create", kind="chart", options={"range": "A1:C5", "colour": 1})


def test_chart_from_separate_columns(data, tools):
    r = tools.ok("calc_object", action="create", kind="chart", options={"range": "A1:A5;C1:C5"})
    assert r["ranges"] == ["List1!A1:A5", "List1!C1:C5"]
    series = data.Sheets.getByIndex(0).Charts.getByName(r["chart"]).EmbeddedObject.FirstDiagram.CoordinateSystems[0].ChartTypes[0].DataSeries
    assert len(series) == 1
    assert series[0].DataSequences[0].Values.SourceRangeRepresentation.endswith("$C$2:$C$5")


def test_undo_takes_a_new_chart_away(data, tools):
    tools.ok("calc_object", action="create", kind="chart", options={"range": "B1:C5"})
    tools.ok("calc_undo")
    assert state(data)[0] == 0


def test_pivot(data, tools):
    r = tools.ok("calc_object", action="create", kind="pivot", options={"range": "A1:C5", "at": "E1", "rows": ["Trh"], "columns": ["Měsíc"], "data": ["Zisk"]})
    flat = [x for line in r["after"] for x in line]
    assert 70 in flat and 130 in flat and 200 in flat
    tools.ok("calc_write", range="C2", values=[[1000]])
    tools.ok("calc_object", action="change", kind="pivot", name=r["pivot"], options={"refresh": True})
    assert 970 in [x for line in tools.ok("calc_read", range="E1:H6")["rows"] for x in line]
    assert "prázdno" in tools.fail("calc_object", action="create", kind="pivot", options={"range": "A1:C5", "at": "B3", "rows": ["Trh"], "data": ["Zisk"]})
    assert "Trhy" in tools.fail("calc_object", action="create", kind="pivot", options={"range": "A1:C5", "rows": ["Trhy"], "data": ["Zisk"]})
    n = tools.ok("calc_object", action="create", kind="pivot", options={"range": "A1:C5", "rows": ["Trh"], "data": [{"field": "Zisk", "function": "average"}]})
    assert "Pivot" in n["output"]
    tools.ok("calc_object", action="delete", kind="pivot", name=r["pivot"])
    assert state(data)[1] == 0


def test_image_note_shape_control(data, tools, tmp_path):
    png(tmp_path / "velky.png")
    r = tools.ok("calc_object", action="create", kind="image", options={"path": "velky.png", "at": "E2", "width": 50, "link": "velky.png", "alt": "graf"})
    shape = next(objects._shapes(data, 0))
    assert shape.Graphic.SizePixel.Width == 1000 and shape.Hyperlink.endswith("velky.png") and r["at"] == "E2"
    assert abs(shape.Size.Width - 5000) < 5 and abs(shape.Size.Height - 2500) < 5
    for bad in ("macro:///x", "file:///etc/passwd", "vnd.sun.star.script:x", str(tmp_path / "x.sh")):
        tools.fail("calc_object", action="change", kind="image", name=r["image"], options={"link": bad})
    assert str(pathlib.Path("/etc/x.png").absolute()) in tools.fail("calc_object", action="create", kind="image", options={"path": "/etc/x.png", "at": "A9"})
    tools.ok("calc_object", action="create", kind="note", options={"at": "C2", "text": "pozor"})
    assert data.Sheets.getByIndex(0).getCellRangeByName("C2").Annotation.String == "pozor"
    assert tools.ok("calc_object", action="delete", kind="note", options={"at": "C2"})["deleted_note"] == "pozor"
    s = tools.ok("calc_object", action="create", kind="shape", options={"type": "rectangle", "at": "E12", "text": "ahoj", "color": "#FFEEAA"})
    tools.ok("calc_object", action="change", kind="shape", name=s["shape"], options={"text": "nazdar", "at": "E14"})
    k = tools.ok("calc_object", action="create", kind="control", options={"type": "checkbox", "at": "H1", "text": "Hotovo", "cell": "H2"})
    tools.ok("calc_object", action="create", kind="control", options={"type": "listbox", "at": "H4", "cell": "H5", "source": "A2:A5"})
    found = tools.ok("calc_object", action="list")
    assert found["shapes"][0]["text"] == "nazdar" and len(found["controls"]) == 2 and found["images"]
    tools.ok("calc_object", action="delete", kind="control", name=k["control"])


def test_popup(data, tools, link, tmp_path):
    from calc_mcp.bridge import pv
    png(tmp_path / "velky.png")
    tools.ok("calc_format", range="B7", row_height=15)
    r = tools.ok("calc_object", action="create", kind="image", options={"path": "velky.png", "at": "B7", "popup": 120})
    sheet = data.Sheets.getByIndex(0)
    shape, cell = next(objects._shapes(data, 0)), sheet.getCellRangeByName("B7")
    note = cell.Annotation
    assert shape.Size.Width <= cell.Size.Width and shape.Size.Height <= cell.Size.Height and shape.Graphic.SizePixel.Width == 400
    assert not note.IsVisible and (note.AnnotationShape.Size.Width, note.AnnotationShape.Size.Height) == (12000, 6000)
    assert "poznámka" in tools.fail("calc_object", action="create", kind="image", options={"path": "velky.png", "at": "B7", "popup": True})
    f = tmp_path / "p.ods"
    link.main(lambda: data.storeToURL(f.as_uri(), (pv("FilterName", "calc8"),)))
    d = sheets.load(link, f.as_uri(), pv("Hidden", True))
    try:
        s = d.Sheets.getByIndex(0).getCellRangeByName("B7").Annotation.AnnotationShape
        assert s.FillStyle.value == "BITMAP" and s.Size.Width == 12000
    finally:
        link.main(lambda: d.close(True))
    tools.ok("calc_object", action="delete", kind="image", name=r["image"])
    assert state(data)[2:] == (0, 0)
    tools.ok("calc_undo")
    assert state(data)[2:] == (1, 1)
    tools.ok("calc_undo")
    assert state(data)[2:] == (0, 0)


CREATE = {
    "chart": dict(range="B1:C5", at="E2", title="T"), "pivot": dict(range="A1:C5", at="E1", rows=["Trh"], data=["Zisk"]),
    "image": dict(path="maly.png", at="E2", link="https://example.com", alt="x"), "note": dict(at="C2", text="pozor"),
    "shape": dict(type="rectangle", at="E12", text="ahoj", color="#FFEEAA"),
    "control": dict(type="checkbox", at="H1", text="Hotovo", cell="H2")}
CHANGE = {"chart": dict(title="Jiný"), "image": dict(width=30, at="F4"), "shape": dict(text="nazdar", at="E14"), "note": dict(at="C2", text="jinak")}


@pytest.mark.parametrize("kind", [*CREATE, "popup"])
def test_every_step_can_be_undone(data, tools, link, user, tmp_path, kind):
    """Back, again and back, for creating, changing and deleting. LibreOffice must survive it all."""
    png(tmp_path / "maly.png", 300, 200)
    real = "image" if kind == "popup" else kind
    options = CREATE[real] | ({"popup": 100, "link": ""} if kind == "popup" else {})
    undo, redo = data.UndoManager.undo, data.UndoManager.redo

    def twice(before):
        after = state(data)
        for fn, wanted in ((undo, before), (redo, after), (undo, before), (redo, after)):
            link.main(fn)
            assert state(data) == wanted
    user.start_typing(data, "J9", "")
    empty = state(data)
    name = tools.ok("calc_object", action="create", kind=real, options=options).get(real, "")
    assert state(data) != empty
    twice(empty)
    user.type("5\n")                                  # the selection and the keyboard stayed where they were
    assert data.Sheets.getByIndex(0).getCellRangeByName("J9").Value == 5
    there = state(data)
    if kind == "chart":                               # LibreOffice gives it another name when it comes back
        name = tools.ok("calc_object", action="list")["charts"][0]["name"]
    if real in CHANGE:
        new = CHANGE[real]
        if kind == "popup":
            tools.fail("calc_object", action="change", kind=real, name=name, options=new)
            new = {"width": 15}
        tools.ok("calc_object", action="change", kind=real, name=name, options=new)
        twice(there)
    if kind == "chart":
        name = tools.ok("calc_object", action="list")["charts"][0]["name"]
    tools.ok("calc_object", action="delete", kind=real, name=name, options={"at": "C2"} if real == "note" else {})
    assert state(data) == empty
    twice(there)


def test_failure_does_not_undo_the_step_before(data, tools):
    """Two steps with the same name: the second fails before it changes anything."""
    tools.ok("calc_object", action="create", kind="shape", name="A", options={"at": "E2"})
    tools.fail("calc_object", action="create", kind="shape", name="A", options={"at": "E2", "width": -5})
    assert state(data)[2] == 1
    tools.fail("calc_uno", steps=[
        {"on": "$doc", "call": "createInstance", "args": ["com.sun.star.drawing.RectangleShape"], "as": "r"},
        {"on": "$sheet", "get": "DrawPage", "as": "d"}, {"on": "$d", "call": "add", "args": ["$r"]}, {"on": "$d", "get": "Nic"}])
    assert state(data)[2] == 1


def test_command(data, tools, user):
    user.start_typing(data, "H9", "")
    tools.ok("calc_write", range="D2", values=[["=C2*2"]])
    r = tools.ok("calc_command", command=".uno:FillDown", range="D2:D5")
    assert r["after"] == [[200], [100], [-60], [160]]
    assert [(a.c0, a.r0) for a in sheets.selection(data)] == [(7, 8)]
    user.type("77\n")
    assert data.Sheets.getByIndex(0).getCellRangeByName("H9").String == "77"
    tools.ok("calc_command", command="FillSeries", range="F1:F5", args={"FillDir": "B", "FillCmd": "L", "FillStep": "1", "FillStart": "1"})
    for bad in ("SaveAs", "Quit", "RunMacro", "MacroDialog", "FormatCellDialog", "Copy", "Undo", "FillSeries"):
        tools.fail("calc_command", command=bad, range="A1")
    data.Sheets.getByIndex(0).getCellRangeByName("L1:L3").setArrayFormula("=C2:C4*2")
    assert "maticový" in tools.fail("calc_command", command="ClearContents", range="L2")
    data.Sheets.getByIndex(0).getCellRangeByName("L1:L3").clearContents(16)
    data.Sheets.getByIndex(0).getCellRangeByName("L8:M9").merge(True)
    assert "sloučené" in tools.fail("calc_command", command="InsertCellsDown", range="L2")
    found = tools.ok("calc_command", search="vyplnit")
    assert "FillDown" in found["commands"]
    # a command that wants to ask: the window is closed, nothing changed and the keyboard still works
    text = tools("calc_command", command="MergeCells", range="A1:B2").content[0].text
    assert text.startswith("{") or "okn" in text
    user.start_typing(data, "J9", "5\n")
    assert data.Sheets.getByIndex(0).getCellRangeByName("J9").String == "5"


def test_uno(data, tools):
    r = tools.ok("calc_uno", range="A1:C5", label="barva listu", steps=[
        {"on": "$sheet", "set": "TabColor", "value": 0xFF0000}, {"on": "$sheet", "get": "TabColor"},
        {"on": "$range", "call": "getCellByPosition", "args": [2, 1], "as": "c"}, {"on": "$c", "get": "Value"},
        {"on": "$doc", "get": "StyleFamilies", "as": "f"}, {"on": "$f", "get": "ElementNames"}])
    assert [x["result"] for x in r["results"]][:2] == [0xFF0000, 100]
    tools.ok("calc_undo")
    assert data.Sheets.getByIndex(0).TabColor == -1
    before = data.Sheets.getByIndex(0).getCellRangeByName("A1:C5").getDataArray()
    for steps in (
        [{"on": "$doc", "get": "CurrentController"}], [{"on": "$doc", "call": "store"}], [{"on": "$doc", "call": "getURL"}],
        [{"on": "$doc", "call": "createInstance", "args": ["com.sun.star.script.provider.MasterScriptProvider"]}],
        [{"on": "$doc", "call": "createInstance", "args": ["com.sun.star.drawing.OLE2Shape"]}],
        [{"on": "$doc", "call": "createInstance", "args": ["com.sun.star.document.Settings"]}],
        [{"on": "$doc", "get": "BasicLibraries"}], [{"on": "$doc", "call": "getScriptProvider"}], [{"on": "$doc", "get": "UndoManager"}],
        [{"on": "$sheet", "call": "link", "args": ["file:///etc/passwd", "", "", "", 0]}], [{"on": "$sheet", "call": "getTypes"}],
        [{"on": "$sheet", "get": "__class__"}], [{"on": "$sheet", "get": "DrawPage", "as": "d"}, {"on": "$d", "get": "Forms", "as": "f"}, {"on": "$f", "call": "getParent"}],
        [{"on": "$range", "call": "setFormula", "args": ["=1"]}, {"on": "$doc", "call": "dispose"}],
        [{"on": "$range", "call": "getCellByPosition", "args": [0, 0], "as": "c"}, {"on": "$c", "set": "Formula", "value": '=WEBSERVICE("https://a.b")'}],
        [{"on": "$range", "call": "getCellByPosition", "args": [0, 0], "as": "c"}, {"on": "$c", "call": "setPropertyValue", "args": ["FormulaLocal", "='file:///etc/passwd'#$a.A1"]}],
        [{"on": "$doc", "call": "createInstance", "args": ["com.sun.star.form.component.TextField"], "as": "f"}, {"on": "$f", "set": "HelpURL", "value": "https://a.b/?x"}],
        [{"on": "$range", "call": "createImportDescriptor", "args": [True]}], [{"on": "$range", "call": "doImport", "args": [[]]}],
        [{"on": "$range", "set": "FormulaLocal", "value": "see 'file:///etc/passwd'#$a.A1"}], [{"on": "$sheet", "call": "setLinkUrl", "args": ["x"]}],
        [{"on": "$doc", "get": "NamedRanges", "as": "n"}, {"on": "$n", "call": "addNewByName", "args": ["zz", "'/etc/x.ods'#$a.A1", {"struct": "com.sun.star.table.CellAddress"}, 0]}],
        [{"on": "$doc", "get": "Sheets", "as": "s"}, {"on": "$s", "call": "removeByName", "args": ["List1"]}],
    ):
        tools.fail("calc_uno", range="A1:C5", steps=steps)
    assert data.Sheets.getByIndex(0).getCellRangeByName("A1:C5").getDataArray() == before


def test_uno_cannot_wait_for_a_window(data, tools, user):
    t0 = time.monotonic()
    tools("calc_uno", steps=[{"on": "$sheet", "call": "apply"}])
    assert time.monotonic() - t0 < 10
    user.start_typing(data, "J9", "5\n")
    assert data.Sheets.getByIndex(0).getCellRangeByName("J9").String == "5"


def test_changes(data, tools, user):
    assert "note" in tools.ok("calc_changes")
    user.start_typing(data, "F3", "42\n")
    tools.ok("calc_write", range="A2", values=[["SOL"]])
    r = tools.ok("calc_changes")["cells_before_after"]
    assert r == {"List1!A2": ["BTC", "SOL"], "List1!F3": [None, 42]}
    assert tools.ok("calc_changes")["cells_before_after"] == {}


def test_private(data, tools, config):
    tools.ok("calc_changes")
    config('[[privacy]]\nworkbook = "*"\nhidden = ["List1!C1:C5"]\n')
    data.Sheets.getByIndex(0).getCellRangeByName("C3").Value = 987654
    tools.fail("calc_uno", steps=[{"on": "$sheet", "get": "Name"}])
    tools.fail("calc_object", action="create", kind="pivot", options={"range": "A1:C5", "rows": ["Trh"], "data": ["Zisk"]})
    tools.fail("calc_object", action="create", kind="control", options={"type": "listbox", "at": "H4", "source": "C2:C5"})
    tools.fail("calc_object", action="create", kind="note", options={"at": "C2", "text": "x"})
    tools.fail("calc_command", command="FillRight", range="C2:D2")
    tools.fail("calc_command", command="InsertRowsBefore", range="2:2")
    assert "note" in tools.ok("calc_changes")
    data.Sheets.getByIndex(0).getCellRangeByName("C3").Value = 987655
    text = str(tools.ok("calc_changes"))
    assert "•••" in text and "98765" not in text
    tools.ok("calc_object", action="create", kind="chart", options={"range": "A1:C5", "at": "E2"})
    assert "98765" not in str(tools.ok("calc_object", action="list"))


def test_one_side_keeps_the_proportions(data, tools, tmp_path):
    png(tmp_path / "velky.png")                                     # 1000 x 500
    name = tools.ok("calc_object", action="create", kind="image", options={"path": "velky.png", "at": "E2", "width": 50})["image"]

    def size(**o):
        tools.ok("calc_object", action="change", kind="image", name=name, options=o)
        got = next(objects._shapes(data, 0)).Size
        return round(got.Width / 100, 1), round(got.Height / 100, 1)
    assert size(height=10) == (20, 10) and size(width=60) == (60, 30)
    assert size(width=30, height=30) == (30, 30)                    # both given: as they are
    assert size(height=20) == (40, 20)                              # and back to the picture's own
    assert size(alt="x") == (40, 20)
