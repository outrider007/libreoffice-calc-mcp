# LibreOffice Calc MCP

[![M8ven Score](https://m8ven.ai/badge/mcp/outrider007-libreoffice-calc-mcp-9n6s77?v=ccb748390ae7187a76aa2389d9561ea8)](https://m8ven.ai/mcp/outrider007-libreoffice-calc-mcp-9n6s77?s=readme)

An MCP server for **Linux and Windows** that lets Claude work in the LibreOffice Calc window **you have open right now** (`.ods`, `.xlsx`). You see every
change at once, can type at the same time, and Ctrl+Z takes back a whole step of Claude's. [Česky](README.cs.md)

![Claude adds a column, totals and a chart to an open spreadsheet while the user types into another cell; a private cell stays hidden and Ctrl+Z takes back a change](docs/demo.gif)

*A real Calc window and the real tools, with made-up data. The chat lines and the labels are only an illustration.*

It does one thing, spreadsheets, and it is made for people who care about what is in them. (For Writer or Impress, take a general LibreOffice
MCP server.)

- **You decide what these tools show Claude.** Hide sheets and cells, or show amounts only as a percentage of a base.
- **Old contents are kept.** Every change by Claude is recorded with what was there before, for good, also after you close the workbook. The
  contents of any changed cell can be put back.
- **It does not save on its own.** The file is never closed, reopened or edited on disk behind your back.
- **No network port.** The server talks to LibreOffice through a pipe on your computer that other accounts cannot open. No tool runs programs
  or a shell, macros are off until you allow them, and a new folder is a question to you first.
- **Most of Calc:** formulas, formats, tables, charts, pivot tables, pictures, filters, printing, PDF ([list](docs/coverage.md)).
- It knows what you have selected ("add this up") and repeats it in the chat.

**Good to know:** what Claude reads from the workbook goes to Anthropic, like anything else you show Claude. The privacy rules are for what
should not. A Claude that can read your files, such as Claude Code, could still open the workbook itself; [SECURITY.md](SECURITY.md) says how
to stop that and what else the rules cannot do.

Status: early. Developed on Arch Linux, KDE on Wayland, LibreOffice 26.8, Python 3.14, with Claude Desktop and Claude Code. Other
distributions and desktops have not been tried yet; reports are welcome.

**Windows is new.** The tests pass on Windows 10 with LibreOffice 26.8. Not tried yet: Windows 11, an account without administrator
rights, and the Claude apps themselves there. The history cannot be locked on Windows, see [below](#lock-the-history-optional).

## Install

**AI agents: read [AGENTS.md](AGENTS.md) first.**

You need LibreOffice from the packages of your system (not Flatpak or Snap) that has been started at least once, Python 3.11+ with the `uno`
module for `/usr/bin/python3` (Debian and Ubuntu: `python3-uno python3-venv`), `pdftoppm` (poppler), and `kdialog` or `zenity` for questions
to you. Quit Claude Desktop first, otherwise its part is skipped.

```sh
git clone https://github.com/outrider007/libreoffice-calc-mcp && cd libreoffice-calc-mcp
/usr/bin/python3 scripts/install.py
```

The installer says what is missing. It needs no root. It makes a Python environment in `~/.local/share/calc-mcp` with packages from PyPI, turns
on the pipe in LibreOffice, registers the server in Claude Code and Claude Desktop, and adds rules to Claude Code (always ask before private
values and macros, never read the history folder). Changed settings files are backed up next to the originals. `--only venv|office|code|desktop`
does single parts, `--undo` puts things back.

### Windows

You need [LibreOffice](https://www.libreoffice.org) 26.8 (64-bit) that has been started at least once; nothing else, it brings its own Python. Close
LibreOffice and quit Claude completely. Get the files with `git clone` as above, or
[as a ZIP](https://github.com/outrider007/libreoffice-calc-mcp/archive/refs/heads/main.zip) and unpack it. Then in PowerShell, in that folder:

```powershell
& "C:\Program Files\LibreOffice\program\python.exe" scripts\install.py
```

It does the same as above and puts everything into `%USERPROFILE%\.calc-mcp`: packages, settings (`config.toml`) and the history. Where this page says
`/usr/bin/python3`, use the program above; where it says `~/.config/calc-mcp` or `~/.local/share/calc-mcp`, look there.

### Then

**First try:** start Claude, open a workbook in Calc, select a few numbers and write *"add this up"*.

**Upgrade:** quit Claude, `git pull && /usr/bin/python3 scripts/install.py`, start Claude again.

Any other MCP client: a stdio server, command `/home/YOU/.local/share/calc-mcp/venv/bin/python -P -m calc_mcp`; on Windows
`C:\Program Files\LibreOffice\program\python.exe` with the argument `C:\Users\YOU\.calc-mcp\calc-mcp-server.py`.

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
| `calc_file` `calc_show` | open, save as, export (asks before a new folder); scroll to a range |
| `calc_destructive` | delete a sheet, delete or overwrite more than 500 filled cells, save over the original |
| `calc_reveal` | the real values of private cells; you are asked every time |

What works from each menu, and what does not: [docs/coverage.md](docs/coverage.md). You can also look through the tools in the
[listing on Glama](https://glama.ai/mcp/servers/outrider007/libreoffice-calc-mcp); they need your own LibreOffice, so they cannot be tried online.

In your Claude app you can safely always allow the tools that only read: `calc_status`, `calc_read`, `calc_find`, `calc_snapshot`,
`calc_goal_seek`, `calc_changes`, `calc_history`. Keep the question for `calc_destructive`, `calc_restore` and `calc_reveal`.

## Settings

`~/.config/calc-mcp/config.toml`, optional. Only you edit it. Czech key names work too. On Windows write paths with `/`, as in
`"C:/Users/you/Documents"`.

```toml
folders = ["~/Documents"]                  # free to open and save; other folders ask you first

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

> **The history folder holds real values, also of cells you hide from Claude.** Let Claude look at the history only through
> `calc_history`, which hides them, and never give an AI the files in `~/.local/share/calc-mcp/history` or a backup of them.

### Saving anywhere

- **Your folders** (`folders`, or Documents when it is not set): no question.
- **Any other folder** your account may write to: a window asks. Tick the box in it and that folder is free from then on, for opening and
  saving. The list is in `~/.config/calc-mcp/allowed-folders.txt`; delete a line to take it back.
- **A system folder** (`/opt`, `/srv`): after the window the system asks for your password itself (needs `pkexec` and
  coreutils 9.5 or newer). It gets a copy that belongs to you; the workbook stays open where it was, because LibreOffice opens files there read-only.

Existing files are never replaced this way. The box needs `kdialog`; with `zenity` you are asked every time.

On Windows, folders only an administrator may write to are refused, and so are network folders (`\\server\share`) unless you list them in `folders`.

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

**Linux only.** On Windows nothing stops a program you run, or an AI agent with access to your files, from deleting the history. A changed line is
still noticed. If the history matters to you, back up `%USERPROFILE%\.calc-mcp\history`.

## Development

`scripts/test.sh` runs everything against LibreOffice in a virtual screen with its own profile; your windows and settings
are not touched. What we learned about LibreOffice the hard way is in [docs/libreoffice-notes.md](docs/libreoffice-notes.md).

## Responsibility

An AI can misunderstand you or make a mistake. That is why Ctrl+Z takes back its steps (except a few things such as page setup and macro
code), old contents stay in the history, and your Claude app asks before the risky tools as long as you leave that question on. Still, look
over what it did, and keep your own backup of workbooks that matter.

This is a free hobby project under the [MIT license](LICENSE): it comes as it is, without any warranty. You use it at your own risk, and the
author is not liable for damage or lost data, including what an AI agent does with it. It is not affiliated with The Document Foundation or
Anthropic.
