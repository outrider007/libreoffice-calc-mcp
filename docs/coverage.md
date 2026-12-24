# What of Calc's menus works, and with which tool

LibreOffice 26.8. "No" is deliberate or not done yet; the reason is given. [Česky](POKRYTI.md)

| Menu | What | Tool |
|---|---|---|
| File | new, open (`.ods .ots .fods .xlsx .xlsm .xls .csv .tsv`), save as, copy (`.ods .xlsx`), export to PDF and CSV | `calc_file` |
| | save over the original | `calc_destructive` |
| | page setup: orientation, fit to pages, header and footer, margins, print range, repeated rows | `calc_format` with `page`; not covered by Ctrl+Z |
| | printing, signing, sending, properties, templates, wizards | no: up to the user |
| Edit | undo | `calc_undo` (Claude's steps only) |
| | redo, clipboard | no: they belong to the user; `calc_structure` copies and moves |
| | find and replace | `calc_find`; `calc_write` with `replace` |
| | LibreOffice's track changes | no: `calc_history` instead |
| | links to other files | no: security; a formula with a link only with `allow_external` |
| View | freeze rows and columns | `calc_format` |
| | scroll to a range | `calc_show`, on request |
| | toolbars, zoom, full screen, split window | no: the window belongs to the user |
| Insert | chart, pivot table, picture, shape, text box, note | `calc_object` |
| | small picture in a cell, large under the mouse | `calc_object`, `image` with `popup`; survives only in `.ods` |
| | check box, list box, spin button | `calc_object`; push buttons no, they run macros |
| | named range | `calc_structure` |
| | function, date, link (`HYPERLINK`) | `calc_write` |
| | sparklines | clear and group with `calc_command`; creating no, only a dialog can |
| | sound, video, OLE object, fontwork, signature line | no |
| Format | font, colors, borders, number formats, alignment, styles, merging, sizes, conditional formatting | `calc_format` |
| | color scales, data bars | `calc_format`, `conditional` with `scale` or `bars` |
| | icon sets | no: LibreOffice crashes when they are made through its API |
| | letter case, indent, page breaks | `calc_command` |
| | own cell style or page style | `calc_uno` |
| Sheet | insert, rename, copy, move, hide, rows and columns | `calc_structure` |
| | delete a sheet | `calc_destructive` |
| | insert or delete cells and shift the rest | `calc_command` (`InsertCellsDown`, `DeleteCell`) |
| | tab color, fill series | `calc_command` |
| | link to a sheet in another file | no: security |
| Data | sort, filter, group, table | `calc_structure` |
| | autofilter | `calc_command` (`DataFilterAutoFilter`) |
| | validity | `calc_format` |
| | pivot table | `calc_object` |
| | goal seek | `calc_goal_seek` |
| | subtotals, consolidation, scenarios | formulas or `calc_uno`; not tried |
| | solver, statistics | no: dialogs only, and the solver crashed LibreOffice |
| | text to columns | `calc_read` and `calc_write` |
| | external data, databases, XML source | no: security |
| Tools | detective (precedents, dependents, errors), recalculate | `calc_command` |
| | protect a sheet | no: up to the user; the protection is respected |
| | spelling, autocorrect, options, extensions | no: up to the user |
| | macros in the workbook (Basic, Python), Basic in LibreOffice | `calc_macro`, `calc_run_macro`; off by default |

`calc_command` works from an approved list, not a list of what is forbidden. Its `search` also shows commands that are not
allowed and names the tool to use instead.
