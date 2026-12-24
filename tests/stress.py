"""Not a test: hammers one open workbook while someone types, to see that the office stays up.

    python tests/stress.py [seconds]
"""
import os
import sys
import time

sys.path[:0] = [os.path.join(os.path.dirname(__file__), "..", "src"), os.path.dirname(__file__)]
import conftest as c  # noqa: E402
from calc_mcp import privacy, sheets, snapshot, status, write  # noqa: E402
from calc_mcp.bridge import Link  # noqa: E402

end = time.time() + float(sys.argv[1] if len(sys.argv) > 1 else 40)
s = c.Sandbox(c.PIPE, str(c.ROOT / "box")).start()
keep = s.wait()
time.sleep(1)
link = Link(c.PIPE)
doc = sheets.open_docs(link)[0]
user = c.User(link, s)
sh = privacy.shield_for(doc, link)
n = lost = 0
try:
    while time.time() < end:
        cell = f"H{n % 50 + 1}"
        doc.Sheets.getByIndex(0).getCellRangeByName(cell).String = ""
        user.start_typing(doc, cell, "12")
        write.write(link, doc, sheets.Area(0, 0, 0, 0, 0), [[n, "text"]], sh)
        snapshot.png(link, doc, sheets.Area(0, 0, 0, 5, 10), sh)
        user.type("34\n")
        lost += doc.Sheets.getByIndex(0).getCellRangeByName(cell).String != "1234"
        write.write(link, doc, sheets.Area(0, 10, 0, 10, 0), [[i, i] for i in range(600)], sh, allow_large=True)
        doc.UndoManager.undo()
        status.status(link)
        n += 1
finally:
    print(f"rounds={n} lost_typing={lost} office_alive={s.proc.poll() is None}")
    s.stop()
