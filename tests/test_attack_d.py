"""Ways around the privacy rules found in the second review. Each test says what must hold."""
import json

import pytest
from com.sun.star.table import CellAddress

from calc_mcp import sheets
from calc_mcp.bridge import pv
from test_privacy import BASE, PRIVATE, PROFIT, RULES, book, cell, clean  # noqa: F401

BY_HEADING = '[[privacy]]\nworkbook = "*"\nhidden = ["Obchody[Zisk]"]\n'


def T(r):
    return r.content[0].text


@pytest.mark.parametrize("command, where, args", [
    ("InsertCellsRight", "A2", {}), ("InsertCell", "A2", {"Flags": ">"}), ("DeleteCell", "A2", {"Flags": "L"}), ("InsertCellsDown", "B2", {}),
    ("DeleteCell", "A2", {"Flags": "R"})])
def test_cells_pushed_out_of_a_private_column(book, tools, config, command, where, args):
    config(BY_HEADING)
    before = cell(book, "A1:D3", "Obchody").getDataArray()
    tools.fail("calc_command", command=command, range=f"Obchody!{where}", args=args)
    clean(T(tools("calc_read", range="Obchody!A1:E5")))
    assert cell(book, "A1:D3", "Obchody").getDataArray() == before


def test_moving_public_cells_still_works(book, tools, config):
    config(BY_HEADING)
    tools.ok("calc_command", command="InsertCellsDown", range="Obchody!A2")
    assert cell(book, "A3", "Obchody").String == "BTC"
    tools.ok("calc_command", command="InsertCellsRight", range="Obchody!C2")
    clean(T(tools("calc_read", range="Obchody")))


def table(book):
    cell(book, "F1:G3", "Volný").setDataArray((("Kus", "Cena"), ("a", 1.0), ("b", 2.0)))
    book.DatabaseRanges.addNewByName("Ceny", cell(book, "F1:G3", "Volný").RangeAddress)
    cell(book, "F4", "Volný").String = "pod tabulkou"


@pytest.mark.parametrize("rule", ["Volný!G8", "Tajna"])
def test_table_rows_push_a_hidden_cell(book, tools, config, rule):
    table(book)
    cell(book, "G8", "Volný").Value = PRIVATE
    book.NamedRanges.addNewByName("Tajna", "$Volný.$G$8", CellAddress(), 0)
    config(f'[[privacy]]\nworkbook = "*"\nhidden = ["{rule}"]\n')
    tools.fail("calc_structure", action="add_table_rows", name="Ceny", rows=[["c", 3]])
    clean(T(tools("calc_read", range="Volný")))
    assert cell(book, "G8", "Volný").Value == PRIVATE


def test_table_with_a_percent_column_still_grows(book, tools):
    book.DatabaseRanges.addNewByName("Tab", cell(book, "A1:C3", "Obchody").RangeAddress)
    cell(book, "A4", "Obchody").String = "pod"
    tools.ok("calc_structure", action="add_table_rows", name="Tab", rows=[["SOL", None, "z"]])
    assert cell(book, "A4", "Obchody").String == "SOL" and cell(book, "A5", "Obchody").String == "pod"


def test_sort_moves_a_named_cell(book, tools, config):
    cell(book, "A1:B5", "Volný").setDataArray((("e", 1.0), ("d", 2.0), ("c", PRIVATE), ("b", 4.0), ("a", 5.0)))
    book.NamedRanges.addNewByName("Plat", "$Volný.$B$3", CellAddress(), 0)
    config('[[privacy]]\nworkbook = "*"\nhidden = ["Plat"]\n')
    for rng in ("Volný!A1:B5", "Volný!A2:B4", "Volný!A:B"):
        tools.fail("calc_structure", action="sort", range=rng, by=["A"], has_header=False)
    clean(T(tools("calc_read", range="Volný")))
    tools.ok("calc_structure", action="sort", range="Volný!A1:A5", by=["A"], has_header=False)


def test_sort_with_a_whole_private_column_goes_on(book, tools):
    tools.ok("calc_structure", action="sort", range="Obchody!A1:C3", by=[{"column": "Trh", "descending": True}])
    assert cell(book, "A2", "Obchody").String == "ETH"
    clean(T(tools("calc_read", range="Obchody")))


@pytest.mark.parametrize("name", ["YTD2026", "ZZZ1", "AB1048577"])
def test_name_that_looks_like_a_cell(book, tools, name):
    book.NamedRanges.addNewByName(name, "$Účet.$B$1", CellAddress(), 0)
    r = tools.ok("calc_write", range="Volný!A1", values=[[f"={name}"], [f"=SUM({name};1)"], [f"={name}:Účet.B2"]])
    clean(json.dumps(r))
    assert r["after"][:2] == [["•••"], ["•••"]]


def test_name_that_looks_like_a_cell_may_be_public(book, tools):
    cell(book, "C5", "Volný").Value = 7
    book.NamedRanges.addNewByName("YTD2026", "$Volný.$C$5", CellAddress(), 0)
    assert tools.ok("calc_write", range="Volný!A1", values=[["=YTD2026"]])["after"] == [[7]]


def test_old_version_under_a_rule_with_a_path(doc, tools, config, link, tmp_path):
    p = tmp_path / "tajne" / "deník.ods"
    p.parent.mkdir()
    s = doc.Sheets
    s.insertNewByName("Osobní", 1)
    cell(doc, "A1", "Osobní").Value = PRIVATE
    link.main(lambda: doc.storeToURL(p.as_uri(), (pv("FilterName", "calc8"),)))
    config(f'[[privacy]]\nworkbook = "{tmp_path}/tajne/*.ods"\nhidden = ["Osobní"]\n')
    d = sheets.load(link, p.as_uri())
    copy = None
    try:
        tools.ok("calc_write", range="List1!A1", values=[[1]], workbook=str(p))
        v = tools.ok("calc_history", action="versions", workbook=str(p))["versions"][0]
        known = {x.RuntimeUID for x in sheets.open_docs(link)}
        r = tools.ok("calc_restore", version=v, open_copy=True, workbook=str(p))
        copy = next(x for x in sheets.open_docs(link) if x.RuntimeUID not in known)
        d.CurrentController.Frame.ContainerWindow.setVisible(False)
        t = T(tools("calc_read", range="Osobní!A1", workbook=r["opened"]))
        assert "•••" in clean(t)
        clean(T(tools("calc_status")))
        q = tmp_path / "jinde.ods"                           # and also after the user saves the copy elsewhere
        link.main(lambda: copy.storeAsURL(q.as_uri(), (pv("FilterName", "calc8"),)))
        assert "•••" in clean(T(tools("calc_read", range="Osobní!A1", workbook="jinde.ods")))
    finally:
        for x in (d, copy):
            if x is not None:
                x.setModified(False)
                x.CurrentController.Frame.ContainerWindow.setVisible(False)


def test_autofill_checks_where_it_ends(book, tools, config):
    cell(book, "A1:A600", "Volný").setDataArray(((1.0,),) * 600)
    assert "calc_destructive" in tools.fail("calc_command", command="AutoFill", range="Volný!A1", args={"EndCell": "A600"})
    assert cell(book, "A600", "Volný").Value == 1
    cell(book, "A2", "Obchody").Value = 1000
    clean(T(tools("calc_command", command="AutoFill", range="Obchody!A2", args={"EndCell": "B2"})))
    assert cell(book, "B2", "Obchody").Value == PROFIT
    for bad in ("Účet.B1", "$Účet.$B$1", "nic", 5):
        tools.fail("calc_command", command="AutoFill", range="Volný!A1", args={"EndCell": bad})
    config("")
    cell(book, "C1:C2", "Volný").setDataArray(((1.0,), (2.0,)))
    tools.ok("calc_command", command="AutoFill", range="Volný!C1:C2", args={"EndCell": "$C$5"})
    assert cell(book, "C5", "Volný").Value == 5


def test_style_in_new_table_rows(book, tools):
    table(book)
    assert "STYLE" in tools.fail("calc_structure", action="add_table_rows", name="Ceny",
                                 rows=[['=STYLE(IF(Účet.B1>40000;"Good";"Bad"))', 1]])


def test_guess_through_other_tools(book, tools):
    def both(name, **args):
        a, b = (tools(name, **json.loads(json.dumps(args).replace("GUESS", g))) for g in ("48731.0", "48732.0"))
        assert a.is_error == b.is_error and T(a).replace("48731", "") == T(b).replace("48732", ""), T(a) + T(b)
    where = "Účet[GUESS]"
    both("calc_object", action="create", kind="note", options={"at": where, "text": "x"})
    both("calc_object", action="create", kind="shape", options={"at": where, "text": "x"})
    both("calc_object", action="create", kind="chart", options={"range": where})
    both("calc_object", action="create", kind="pivot", options={"range": where, "data": ["x"]})
    both("calc_object", action="create", kind="pivot", options={"range": "Volný!A1:B2", "at": where, "data": ["x"]})
    both("calc_object", action="create", kind="control", options={"at": "Volný!A1", "cell": where})
    both("calc_object", action="create", kind="control", options={"at": "Volný!A1", "type": "listbox", "source": where})
    both("calc_structure", action="copy", range="Volný!A1", to=where)
