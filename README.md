# LibreOffice Calc MCP

Lets Claude work in the LibreOffice Calc window **you have open right now**. You see every change at once, can type at the
same time, and Ctrl+Z takes back a whole step of Claude's. [Česky](README.cs.md)

- Knows what you have selected ("add this up") and repeats it in the chat.
- Nothing is saved unless you say so. The file is never closed, reopened or edited on disk behind your back.
- Permanent history of every workbook Claude has changed: who, when, what was there before. Any cell can be put back.
- You decide what Claude must not see: hidden sheets and cells, or amounts shown only as a percentage of a base.
- Local only: a pipe that only your account can open. No network port, no tool that runs programs or a shell. Macros are off
  until you allow them.

> **The history folder holds real values, also of cells you hide from Claude.** Let Claude look at the history only through
> `calc_history`, which hides them, and never give an AI the files in `~/.local/share/calc-mcp/history` or a backup of them.
> **AI agents: read [AGENTS.md](AGENTS.md) before installing or using this.**

Status: early. Linux only. Developed on Arch Linux, KDE on Wayland, LibreOffice 26.8, Python 3.14, with Claude Desktop and Claude
Code. Other distributions and desktops have not been tried yet; reports are welcome.

## Install

```sh
git clone https://github.com/outrider007/libreoffice-calc-mcp && cd libreoffice-calc-mcp
/usr/bin/python3 scripts/install.py            # --only venv|office|code|desktop for single parts, --undo to put things back
```

The installer says what is missing. It needs LibreOffice from the packages of your system (not Flatpak or Snap), the `uno` module for
`/usr/bin/python3` (Debian and Ubuntu: `python3-uno python3-venv`), Python 3.11+, `pdftoppm` (poppler), and `kdialog` or `zenity` for
questions to you. Quit Claude Desktop before `--only desktop`. It backs up every settings file it changes.

Any other MCP client: a stdio server, command `~/.local/share/calc-mcp/venv/bin/python -m calc_mcp`.

## Tools

| Tool | What it does |
|---|---|
| `calc_status` `calc_read` `calc_find` `calc_snapshot` | open workbooks and the selection, cells, search, a picture of a range |
| `calc_write` `calc_format` `calc_structure` | values, formulas and replacing text; looks, color scales, data bars, page setup; sheets, rows, tables, sorting, filters |
| `calc_goal_seek` | which input gives the wanted result |
| `calc_object` | charts, pivot tables, pictures, notes, shapes, form controls |
| `calc_command` `calc_uno` | menu commands from an approved list; steps on the objects of the workbook, for the rest |
| `calc_macro` `calc_run_macro` | macros (Basic, Python); off until you allow them, and you confirm every run unless you turn that off |
| `calc_changes` | what differs since the last look |
| `calc_undo` `calc_history` `calc_restore` | take back Claude's step, permanent history, put old contents back |
| `calc_file` `calc_show` | open, save as, export (allowed folders only); scroll to a range |
| `calc_destructive` | delete a sheet, delete or overwrite more than 500 filled cells, save over the original |
| `calc_reveal` | the real values of private cells; you are asked every time |

What works from each menu, and what does not: [docs/coverage.md](docs/coverage.md).

It is safe to always allow the reading tools. Keep the question for `calc_destructive`, `calc_restore` and `calc_reveal`.

## Settings

`~/.config/calc-mcp/config.toml`, optional. Only you edit it. Czech key names work too.

```toml
folders = ["~/Documents"]                  # where calc_file may open and save

macros = false                             # true: Claude may write macros, and run them when you confirm
# macros_without_asking = true             # no question before a macro runs, only the permissions of your Claude app decide

[[privacy]]
workbook = "journal*.ods"
hidden = ["Personal", "Account!D1:D5"]      # a whole sheet, or cells

[[privacy.percent]]
cells = "Trades[Profit]"                    # the column under a heading: survives inserted rows and columns
base = "Account!B1"                         # 100 %; hidden automatically, with the cells it is computed from
# allow_write = true                        # see SECURITY.md
```

## Troubleshooting

- **"LibreOffice is not running"** although it is: run `scripts/install.py --only office`, then close and open Calc once.
- **Claude does not see the tools:** quit Claude Desktop completely (also from the tray) and start it again; in Claude Code use `/mcp`.
- **A call timed out:** LibreOffice probably shows a window that waits for you. Close it; the change was taken back.
- **"The workbook is not read":** a privacy rule matches nothing, e.g. after a heading was renamed. The message says which one.
- **After an upgrade to a new Python:** run `scripts/install.py --only venv`.
- **Removing it:** `scripts/lock_history.py --unlock` if you locked the history, then `scripts/install.py --undo`. The history stays in
  `~/.local/share/calc-mcp/history`; delete it yourself if you do not want it.

## Lock the history (optional)

`sudo /usr/bin/python3 -I scripts/lock_history.py --install` makes the history append-only for your own account, so neither
Claude nor another program can delete or rewrite it. `--test` tries it first, `--unlock` removes it.

## Development

`scripts/test.sh` runs everything against LibreOffice in a virtual screen with its own profile; your windows and settings
are not touched. What we learned about LibreOffice the hard way is in [docs/libreoffice-notes.md](docs/libreoffice-notes.md).
