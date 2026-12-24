# Security

LibreOffice Calc MCP runs with the rights of your account, outside any sandbox. This says what it protects, and what it cannot.

## Who can reach it

- LibreOffice listens on a local pipe (a socket file owned by you that other accounts cannot open). No network port is opened.
  Before connecting, LibreOffice Calc MCP checks the owner and the permissions of the pipe.
- Claude starts LibreOffice Calc MCP itself and talks to it over stdin/stdout.
- **Any program running under your own account can use the same pipe**, just as it can read your files. That is how the pipe of
  LibreOffice works; LibreOffice Calc MCP cannot prevent it.

## What Claude can do with it

- There is no tool that runs programs or a shell.
- Macros are off. When you turn them on (`macros = true`), remember that **a macro can do whatever your account can**, also read
  files and settings LibreOffice Calc MCP keeps away from Claude. So every run is a separate question to you with the beginning of the code, and
  macros do not work while a workbook with privacy rules is open. LibreOffice Calc MCP never runs macros of files it opens itself.
  `macros_without_asking = true` removes the question: then only the permissions of your Claude app stand between a text in a
  workbook that misleads Claude and a macro. Afterwards restart the Claude app; for Claude Code also run
  `scripts/install.py --only code`, which removes its rule to ask. Private values always ask.
- **The question window takes the keyboard.** Enter, Space and Esc refuse, but an arrow key or Tab and then Enter allows, also when you
  were only typing into a table and did not notice the window. When it opens, stop typing and read it. Every answer is written to the
  history with its time; ask Claude for it (`calc_history`).
- `calc_command` runs only menu commands from a fixed list: nothing with files, the clipboard, macros or settings.
- `calc_uno` gets, sets and calls on parts of a workbook only. Every object on the way is checked; windows, storages, scripts, links
  and imports are out of reach. It does not work at all in a workbook with privacy rules.
- Formulas that read the web, other programs or other files are refused without an explicit parameter; workbooks under a
  privacy rule and the history can never be read that way.
- Files are opened and stored only in the folders from the settings; existing files are never overwritten by `calc_file`.
- Text in cells is data. The server says so to Claude, but a language model can be fooled: keep the question for the
  destructive tools.

## Privacy rules

Everything that returns contents passes one filter: values, formulas, search, the selection, pictures, history, error texts.
Cells computed from private ones are private too. When a rule matches nothing or the settings are broken, the workbook is not read.

What they cannot do:

- **Other tools read files directly.** Claude Code can open the `.ods` file or the history folder, unless you deny it. Keep
  private workbooks out of folders Claude works in.
- One known amount together with its percentage gives the base. Percentages computed from visible cells are therefore hidden,
  unless you set `allow_write = true`.
- **The history on your disk holds real values**, otherwise nothing could be restored. `calc_history` hides them, the files and their
  backups do not. Never give them to an AI.
- You may always tell Claude the numbers yourself, or allow `calc_reveal`.

## History

Lines are chained by SHA-256, so a changed or missing line is noticed (not one missing at the very end). Without
`scripts/lock_history.py` any program of your account can still delete the files. The lock is taken off by root only.

## Keeping Claude Code away from the files themselves

The installer adds the first rule to `~/.claude/settings.json`; add the second one yourself for the place of your private workbooks.
They stop the Read tool, not every possible shell command:

```json
{"permissions": {"deny": ["Read(~/.local/share/calc-mcp/history/**)", "Read(~/Documents/private/**)"]}}
```

## Reporting

Please use GitHub's private vulnerability reporting.
