"""PNG of a range. Rendered from an in-memory copy, so the user's page setup stays untouched."""
from __future__ import annotations

import subprocess

import uno

from .bridge import pv
from .errors import CalcError
from .sheets import Area, dump, get_range, private_copy

MAX_SIDE = 1280


def png(link, doc, a: Area, shield) -> bytes:
    with private_copy(link, doc, unlock=shield.active) as copy:
        shield.scrub(doc, copy)
        sheet = copy.Sheets.getByIndex(a.sheet)
        sheet.IsVisible = True
        rng = get_range(copy, a)
        style = copy.StyleFamilies.getByName("PageStyles").getByName(sheet.PageStyle)
        sheet.setPrintAreas(())
        sheet.setPrintTitleRows(False)
        sheet.setPrintTitleColumns(False)
        sheet.removeAllManualPageBreaks()
        for name, value in (("HeaderIsOn", False), ("FooterIsOn", False), ("PrintGrid", True), ("PrintHeaders", True),
                            ("LeftMargin", 0), ("RightMargin", 0), ("TopMargin", 0), ("BottomMargin", 0),
                            ("IsLandscape", False), ("CenterHorizontally", False), ("CenterVertically", False),
                            ("Width", min(rng.Size.Width + 2200, 500000)), ("Height", min(rng.Size.Height + 1000, 500000)),
                            ("ScaleToPages", 1)):
            style.setPropertyValue(name, value)
        filter_data = uno.Any("[]com.sun.star.beans.PropertyValue", (pv("Selection", rng), pv("ExportNotes", False)))      # their icons are not in the window
        pdf = dump(link, copy, "calc_pdf_Export", (pv("FilterData", filter_data),))
    p = subprocess.run(["pdftoppm", "-png", "-singlefile", "-scale-to", str(MAX_SIDE), "-"], input=pdf,
                       capture_output=True, timeout=15)
    if p.returncode or not p.stdout.startswith(b"\x89PNG"):
        raise CalcError("no_picture")
    return p.stdout
