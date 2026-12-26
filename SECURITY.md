# Security

LibreOffice Calc MCP runs with the rights of your account, outside any sandbox. This says what it protects, and what it cannot.

## Who can reach it

- LibreOffice listens on a local pipe (a socket file owned by you that other accounts cannot open). No network port is opened.
  Before connecting, LibreOffice Calc MCP checks the owner and the permissions of the pipe.
- Claude starts LibreOffice Calc MCP itself and talks to it over stdin/stdout.
- **Any program running under your own account can use the same pipe**, just as it can read your files. That is how the pipe of
  LibreOffice works; LibreOffice Calc MCP cannot prevent it.

**What Claude reads goes to Anthropic**, like anything else you show Claude, also the values you allow with `calc_reveal`. The privacy rules below
decide what these tools hand over.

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
- Formulas that read the web or other files are refused without an explicit parameter; workbooks under a
  privacy rule and the history can never be read that way. `DDE` and `RTD` are always refused.
- Files are opened and stored without a question only in your folders from the settings and in those you allowed for good in the window
  (`~/.config/calc-mcp/allowed-folders.txt`). Anywhere else you are asked, and the window shows the real place, with links followed. The box
  for your home folder, `/` or `/mnt` never counts for their subfolders. Claude cannot reach the settings or the history through these tools.
- `calc_file` never overwrites an existing file, and saves only `.ods`, `.xlsx`, `.pdf` and `.csv`. Saving over the file of an open workbook is
  `calc_destructive`.
- **System folders need your password, and only the system sees it.** LibreOffice Calc MCP starts `pkexec` with one fixed command, `cp`, which
  refuses to replace a file. You are asked every time. When the password window opens and you have not just allowed such a file, close it.
- Text in cells is data. The server says so to Claude, but a language model can be fooled: keep the question for the
  destructive tools.

### On Windows

- The pipe of LibreOffice is a named pipe of Windows. Before connecting, the server asks Windows which process holds the other end and refuses one that
  runs under another account, or whose account cannot be found out. It also reads who may write to the pipe. Other accounts of the computer may
  read from it in Windows' default, which gives them nothing: LibreOffice answers only those who can write.
- **A gap in LibreOffice itself:** another account of the same computer can make a pipe of that name before you start LibreOffice, and LibreOffice joins it.
  That account could then control your LibreOffice. This server notices it, refuses to connect and tells you to close LibreOffice, but only
  once Claude uses it. On a computer you share with people you do not trust, do not install this.
- **The history has no lock.** `scripts/lock_history.py` is for Linux; here any program of your account can delete the history.
- The settings, the history and the list of allowed folders are in `%USERPROFILE%\.calc-mcp`, which other ordinary accounts cannot read with the usual
  rights of Windows. Folders only an administrator may write to are refused, the server never asks for more rights.
- A file has many names there (`C:\x\a.ods`, `file:///c|/x/a.ods`, `DENIK~1.ODS`, `\\?\C:\x\a.ods`, links and junctions). The folders, the privacy
  rules and the history are compared with the one real name, whatever the letter case. An address that cannot be understood counts as private.
- **Files on other computers (`\\server\share`) are refused before anything asks for them**, because Windows sends your sign-in data to
  the server with the first question. Only folders you write into the settings (`folders`) or into `allowed-folders.txt` are possible. A
  network drive with a letter counts as its server.
- Devices, streams (`a.ods:b`), reserved names (`CON`) and names ending with a dot or a space are refused.
- With `allow_external`, the address a formula reads must stand in it whole, so that it can be checked.
- In `config.toml` write paths as `'C:\private\*'` in single quotes or `"C:/private/*"`.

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
`scripts/lock_history.py` any program of your account can still delete the files. The lock is taken off by root only, and it exists on Linux only.

## Keeping Claude Code away from the files themselves

The installer adds the first rule to `~/.claude/settings.json`; add the second one yourself for the place of your private workbooks.
They stop the Read tool, not every possible shell command:

```json
{"permissions": {"deny": ["Read(~/.local/share/calc-mcp/history/**)", "Read(~/Documents/private/**)"]}}
```

## Reporting

Please use GitHub's private vulnerability reporting.
