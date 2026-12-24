"""Permanent history of a workbook, independent of Ctrl+Z.

journal.py   append-only lines, each holding the hash of the previous one
versions.py  whole workbooks
track.py     ties both to an open document and finds what the user changed

Nothing here deletes or rewrites anything in the history folder, and no tool can.
"""
