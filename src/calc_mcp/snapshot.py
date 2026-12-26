"""PNG of a range. Rendered from an in-memory copy, so the user's page setup stays untouched."""
from __future__ import annotations

import subprocess

import uno

from . import system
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
        if system.WINDOWS:                        # no pdftoppm there
            return _drawn_by_office(link, copy, sheet, rng, style)
        filter_data = uno.Any("[]com.sun.star.beans.PropertyValue", (pv("Selection", rng), pv("ExportNotes", False)))      # their icons are not in the window
        pdf = dump(link, copy, "calc_pdf_Export", (pv("FilterData", filter_data),))
    p = subprocess.run(["pdftoppm", "-png", "-singlefile", "-scale-to", str(MAX_SIDE), "-"], input=pdf,
                       capture_output=True, timeout=15)
    if p.returncode or not p.stdout.startswith(b"\x89PNG"):
        raise CalcError("no_picture")
    return p.stdout


def _drawn_by_office(link, copy, sheet, rng, style) -> bytes:
    """The PNG filter of Calc draws the first printed page with 96 dots per inch and cannot enlarge it, so the page itself gets the size
    of the picture and its contents are scaled to it."""
    for i in range(copy.Sheets.Count):
        copy.Sheets.getByIndex(i).setPrintAreas(())
    sheet.setPrintAreas((rng.RangeAddress,))
    w, h = style.Width, style.Height
    k = min(4.0, max(0.1, (MAX_SIDE - 1) / 96 * 2540 / max(w, h)))
    style.Width, style.Height = int(w * k), int(h * k)
    if k > 1:
        style.PageScale = int(100 * k)            # below 1 ScaleToPages does it and nothing can run over the edge
    data = dump(link, copy, "calc_png_Export")
    if not data.startswith(b"\x89PNG"):
        raise CalcError("no_picture")
    return data
