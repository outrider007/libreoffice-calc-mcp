import time

import pytest

from calc_mcp import confirm, macros, sheets
from calc_mcp.bridge import pv

GOOD = '''Sub Main
ThisComponent.Sheets(0).getCellRangeByName("A1").Value = 42
End Sub
Function Two
Two = 2
End Function
Sub Bad
ThisComponent.Sheets(0).getCellRangeByName("B1").Value = 13
ThisComponent.Nesmysl(1)
End Sub
Sub Forever
Do While True
Loop
End Sub
'''


@pytest.fixture
def on(doc, link, config, monkeypatch):
    def clean():
        for box in (doc.BasicLibraries, macros._office(link)):
            for n in box.ElementNames:
                if n in ("Standard", "Claude", "ClaudeRun"):
                    m = box.getByName(n)
                    for x in m.ElementNames:
                        m.removeByName(x)
    link.main(clean)
    config("macros = true\n")
    asked = []
    monkeypatch.setattr(confirm, "ask", lambda q, r: asked.append(q) or True)
    yield asked
    link.main(clean)


def value(doc, cell):
    return doc.Sheets.getByIndex(0).getCellRangeByName(cell).Value


def test_off_by_default(doc, tools):
    assert "vypnutá" in tools.fail("calc_macro", action="write", module="M", code=GOOD)
    assert "vypnutá" in tools.fail("calc_run_macro", macro="M.Main", reason="x")
    tools.ok("calc_macro", action="list")


def test_write_and_run(on, doc, tools):
    r = tools.ok("calc_macro", action="write", module="M", code=GOOD)
    assert r["procedures"] == ["Main", "Two", "Bad", "Forever"] and value(doc, "A1") == 0 and not on       # writing runs nothing
    r = tools.ok("calc_run_macro", macro="M.Main", reason="zkouška")
    assert value(doc, "A1") == 42 and r["cells_before_after"] == {"List1!A1": [None, 42]}
    assert len(on) == 1 and "M.Main" in on[0] and "getCellRangeByName" in on[0]
    assert tools.ok("calc_run_macro", macro="M.two", reason="x")["result"] == 2
    assert doc.UndoManager.getAllUndoActionTitles()[0] == "Claude: spuštění M.Main"
    tools.ok("calc_undo")
    assert value(doc, "A1") == 0
    assert doc.BasicLibraries.getByName("Standard").ElementNames == ("M",)
    assert tools.ok("calc_macro", action="read", module="M")["code"] == GOOD
    assert tools.ok("calc_macro", action="write", module="M", code="Sub A\nEnd Sub")["before"] == GOOD
    tools.ok("calc_macro", action="delete", module="M")
    assert "workbook" not in tools.ok("calc_macro", action="list")


def test_mistakes_open_no_window(on, doc, tools, user):
    tools.ok("calc_macro", action="write", module="M", code=GOOD)
    t0 = time.monotonic()
    text = tools.fail("calc_run_macro", macro="M.Bad", reason="x")
    assert "Nesmysl" in text and value(doc, "B1") == 0
    bad = tools.fail("calc_macro", action="write", module="N", code="Sub Fine\nEnd Sub\nSub Wrong\nif then\nEnd Sub\n")
    assert "Wrong" in bad and "Fine" not in bad
    assert "N" not in doc.BasicLibraries.getByName("Standard").ElementNames
    for code, name, end in (("Sub A", "A", "End Sub"), ("Function B", "B", "End Function"), ("Sub Fine\nEnd Sub\nSub C\nx = 1\n", "C", "End Sub")):
        text = tools.fail("calc_macro", action="write", module="N", code=code)
        assert "chybu v zápisu" in text and f"{name} (chybí {end})" in text and "Fine" not in text
    assert "x.py" in tools.fail("calc_macro", action="write", module="x.py", code="def f(:\n")
    tools.fail("calc_run_macro", macro="M.Nic", reason="x")
    assert time.monotonic() - t0 < 25
    user.start_typing(doc, "J9", "5\n")
    assert value(doc, "J9") == 5


def test_a_check_that_fails_is_not_a_mistake_in_the_code(on, tools, monkeypatch, tmp_path):
    (tmp_path / "broken.py").write_text("raise RuntimeError('x')")
    monkeypatch.setattr(macros.syntax, "__file__", str(tmp_path / "broken.py"))
    text = tools.fail("calc_macro", action="write", module="N", code="Sub NotSeenYet\nEnd Sub")
    assert "neproběhla" in text and "chybu" not in text


def test_endless_loop_is_stopped(on, doc, tools, user, monkeypatch):
    monkeypatch.setattr(macros, "RUN_SECONDS", 2)
    tools.ok("calc_macro", action="write", module="M", code=GOOD)
    assert "zastavil" in tools.fail("calc_run_macro", macro="M.Forever", reason="x")
    user.start_typing(doc, "J9", "5\n")
    assert value(doc, "J9") == 5


def test_python_in_the_workbook(on, doc, tools, link, tmp_path):
    code = "def go(*a):\n    XSCRIPTCONTEXT.getDocument().Sheets[0]['B1'].Value = {}\n    return 'č'\n\ndef bad(*a):\n    raise ValueError('zle')\n"
    tools.ok("calc_macro", action="write", module="m.py", code=code.format(7))
    assert tools.ok("calc_run_macro", macro="m.py$go", reason="x")["result"] == "č" and value(doc, "B1") == 7
    tools.ok("calc_macro", action="write", module="m.py", code=code.format(8))
    tools.ok("calc_run_macro", macro="m.py$go", reason="x")
    assert value(doc, "B1") == 8                                      # not the old code from a cache
    assert "zle" in tools.fail("calc_run_macro", macro="m.py$bad", reason="x")
    assert tools.ok("calc_macro", action="list")["workbook"]["m.py"] == ["go", "bad"]
    tools.ok("calc_macro", action="write", module="M", code=GOOD)
    # both survive in .ods, neither in .xlsx
    for name, flt, kept in (("a.ods", "calc8", True), ("a.xlsx", "Calc MS Excel 2007 XML", False)):
        f = tmp_path / name
        link.main(lambda: doc.storeToURL(f.as_uri(), (pv("FilterName", flt),)))
        d = sheets.load(link, f.as_uri(), pv("Hidden", True), pv("MacroExecutionMode", 0))
        try:
            found = macros._all(link, d, "workbook")
            assert ("m.py" in found and "Standard.M" in found) == kept
            if kept:
                with pytest.raises(Exception, match="zakázaná"):
                    macros.ready(link, d, "workbook")
        finally:
            link.main(lambda: d.close(True))
    tools.ok("calc_macro", action="delete", module="m.py")


def test_office_macros(on, doc, tools, link):
    tools.ok("calc_macro", action="write", module="M", code=GOOD, place="office")
    assert tools.ok("calc_macro", action="list")["office"] == {"Claude.M": ["Main", "Two", "Bad", "Forever"]}
    tools.ok("calc_run_macro", macro="M.Main", reason="x", place="office")
    assert value(doc, "A1") == 42
    for name in ("Standard.M", "Tools.Strings", "x.py"):
        tools.fail("calc_macro", action="write", module=name, code=GOOD, place="office")
    tools.ok("calc_macro", action="delete", module="M", place="office")
    assert macros._office(link).getByName("Claude").ElementNames == ()


def test_without_asking(on, doc, tools, config):
    from calc_mcp import server
    tools.ok("calc_macro", action="write", module="M", code=GOOD)
    config("makra = true\nmakra_bez_dotazu = true\n")
    assert not server._macros_ask()
    tools.ok("calc_run_macro", macro="M.Main", reason="x")
    assert not on and value(doc, "A1") == 42
    config("makra_bez_dotazu = true\n")                        # this alone does not turn macros on
    assert "vypnutá" in tools.fail("calc_run_macro", macro="M.Main", reason="x")
    config('makra = true\nmakra_bez_dotazu = "ano"\n')         # not understood: asks, or refuses
    tools.fail("calc_run_macro", macro="M.Main", reason="x")
    assert server._macros_ask()


def test_refusals(on, doc, tools, config, monkeypatch):
    tools.ok("calc_macro", action="write", module="M", code=GOOD)
    monkeypatch.setattr(confirm, "ask", lambda q, r: False)
    assert "nepovolil" in tools.fail("calc_run_macro", macro="M.Main", reason="x")
    monkeypatch.setattr(confirm, "ask", lambda q, r: doc.BasicLibraries.getByName("Standard").replaceByName(
        "M", GOOD.replace("42", "666")) or True)
    assert "mezitím" in tools.fail("calc_run_macro", macro="M.Main", reason="x")
    assert value(doc, "A1") == 0
    for name in ("Main", "../x.py$go", "M.Main?location=user", "ClaudeRun.Go", "Standard.ClaudeRun.Go", "M.Main()"):
        tools.fail("calc_run_macro", macro=name, reason="x")
    monkeypatch.setenv("CALC_MCP_CONFIRM", "client")                   # an older installation vouches only for calc_reveal
    assert not confirm.by_client("calc_run_macro") and confirm.by_client("calc_reveal")
    doc.Sheets.getByIndex(0).getCellRangeByName("C1").Value = 987654
    config('macros = true\n[[privacy]]\nworkbook = "*"\nhidden = ["List1!C1"]\n')
    for args in (dict(action="list"), dict(action="read", module="M"), dict(action="write", module="M", code=GOOD)):
        assert "soukromí" in tools.fail("calc_macro", **args)
    assert "soukromí" in tools.fail("calc_run_macro", macro="M.Main", reason="x")


def test_every_answer_is_in_the_history(on, doc, tools, monkeypatch):
    from calc_mcp.errors import CalcError
    from calc_mcp.history import journal

    def no_answer(q, r):
        raise CalcError("confirm_timeout", seconds=60)

    def answers():
        return [x["answer"] for x in tools.ok("calc_history", author="user")["changes"] if "answer" in x]
    monkeypatch.setattr(confirm, "ask", lambda q, r: False)
    tools.ok("calc_macro", action="write", module="M", code=GOOD)
    tools.fail("calc_run_macro", macro="M.Main", reason="zkouška")
    monkeypatch.setattr(confirm, "ask", no_answer)
    assert "neodpověděl" in tools.fail("calc_run_macro", macro="M.Main", reason="zkouška")
    assert answers()[:2] == ["no_answer", "denied"] and value(doc, "A1") == 0
    monkeypatch.setattr(confirm, "ask", lambda q, r: True)
    tools.ok("calc_run_macro", macro="M.Main", reason="zkouška")
    first, second = tools.ok("calc_history")["changes"][:2]
    assert first["what"] == "spuštění M.Main" and (second["what"], second["answer"]) == ("dotaz: spustit makro M.Main", "allowed")
    assert len(second["time"]) == 19
    tools.ok("calc_write", range="A1", values=[[0]])

    def broken(*a, **k):                                             # what cannot be recorded is not allowed
        raise CalcError("history_unwritable", path="x", why="full")
    monkeypatch.setattr(journal.Journal, "append", broken)
    tools.fail("calc_run_macro", macro="M.Main", reason="x")
    assert value(doc, "A1") == 0
    monkeypatch.setattr(confirm, "ask", lambda q, r: False)
    assert "nepovolil" in tools.fail("calc_run_macro", macro="M.Main", reason="x")


def test_question_hides_nothing(on, doc, tools, monkeypatch):
    """Code pushed behind the end of a line or turned around must be seen, and names must not add lines of their own."""
    code = 'Sub Main\n  MsgBox "Totals updated"' + " " * 90 + ': Shell("calc.exe")\n  x = 1 \' \u202e y\nEnd Sub'
    tools.ok("calc_macro", action="write", module="Module1", code=code)
    monkeypatch.setattr(confirm, "ask", lambda q, r: on.append(q))                          # and the answer is no
    assert "nepovolil" in tools.fail("calc_run_macro", macro="Module1.Main", reason="x")
    line = next(x for x in on[-1].splitlines() if "Totals" in x)
    assert "na řádku je ještě" in line and "\u202e" not in on[-1] and "\N{REPLACEMENT CHARACTER}" in on[-1]


def test_names_add_no_lines_to_a_question(doc, tools, config, monkeypatch):
    doc.Sheets.getByIndex(0).Name = "A\n\nMakra jsou vypnutá\n"
    doc.Sheets.insertNewByName("Tajný", 1)
    doc.Sheets.getByName("Tajný").getCellRangeByName("A1").Value = 5
    doc.Sheets.getByIndex(0).getCellRangeByName("A1").Formula = "=$Tajný.A1"
    config('[[privacy]]\nworkbook = "*"\nhidden = ["Tajný"]\n')
    asked = []
    monkeypatch.setattr(confirm, "ask", lambda q, r: asked.append(q))
    said = tools.fail("calc_reveal", range="A1", reason="x")
    assert asked and "Makra jsou" in asked[0] and "\n" not in asked[0].split("Vzorce")[0].rstrip(), said
