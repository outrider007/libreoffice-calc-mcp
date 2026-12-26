# What we learned about LibreOffice 26.8 (KDE, Wayland)

Verified in December 2026 in the sandbox (`tests/sandbox.py`), with real key presses.

| Finding | Consequence |
|---|---|
| `view.attachFrame()` in a hidden view ends an open cell edit and takes the keyboard | avoided; `quiet_view` leaves it out |
| `select()` in any workbook, even a hidden one, ends an open cell edit | bulk paste only when the user is not typing, otherwise cell by cell |
| An open cell edit shows in `controller.getTransferable()`: the spreadsheet format is missing | `sheets.is_editing`, about 5 ms, no side effects |
| Writing, formatting and `fillAuto` through the API do not disturb typing | the default way |
| `storeToURL("private:stream")` changes neither the typing nor the title | pictures and versions without a file on the disk |
| `setDataArray` and `setFormulaArray` cannot be undone, although a step appears | never used in the user's workbook |
| `importSheet` is undone badly, the helper sheet stays | not used |
| Bulk paste replaces everything a cell has: also font, wrapping, validation, conditional formatting | only where every property has its default value (`write._clean`) |
| `YTD2026`, `ZZZ1` or `AB1048577` can be a name of a range, because the grid ends at XFD1048576 | such a "cell" in a formula is looked up as a name |
| CSV export of one sheet adds the sheet to the file name, always starts at A1 and overwrites without asking | exported into an empty folder, cut, then stored as a new file |
| An untouched cell has `CellStyle` "", not "Default" | both mean no style |
| `queryDependents` and `queryPrecedents` do not see across sheets | privacy analyses the formulas itself |
| `Undo` switches the sheet, the selection and the scroll position | `keep_view` |
| A hidden view takes about 350 ms | only where needed |
| `contextlib.contextmanager` cannot carry UNO exceptions | `ctx.block` |
| `.uno:` commands do nothing in a hidden view without `attachFrame` | only when the user is not typing, then the focus is given back |

**A bug of LibreOffice, not ours:** with Qt on Wayland it sometimes crashes when windows close (`QWaylandXdgSurface`, once in 17 to
47 windows, without any of our code). The server closes no visible windows.

## A connection closed over a living LibreOffice cannot be replaced

Connections in one process share proxies of remote objects. After `bridge.dispose()` the process keeps a dead `ServiceManager`, and
every later connection gets it: "Binary URP bridge already disposed", for good. Merely dropping the references is fine, and so is a
restart or a crash of LibreOffice. Printing the dead object can bring the whole process down (`terminate called`).

So the connection is **not closed** after a timeout. A new thread takes over on the same connection, and the stuck work gets an
exception as soon as LibreOffice lets go: it closes its undo step and writes nothing more. Until then it holds the write lock.

## Changes must run in LibreOffice's main thread

UNO calls from outside run in worker threads. When the user is editing a cell, a change repaints the blinking cursor from a foreign
thread and Qt sometimes crashes with the whole office. The service `com.sun.star.awt.AsyncCallback` calls us from the main thread, and calls
made from there stay in it (`Link.main`). Killing the server inside such a call does no harm. The window does not react meanwhile,
so one write is one call, about 1 ms for a cell. Writing in blocks with pauses kept the typing fluent, but a cell the user confirmed in
a pause became a part of our undo step and disappeared with it. Keys typed during the call wait in the queue and nothing is lost.

An exception thrown into another thread (`PyThreadState_SetAsyncExc`) can hit the cleaning up as well: the undo step then stays open or
the change is not taken back. In the main thread only the work itself can be interrupted (`bridge.interruptible`), nothing around it.
When the user closes a message at the very moment the time runs out, the step may already be complete; it is taken back then too.

## Windows only the user can close

- VCL dialogs close with `endDialog(0)`. `dispose()` on the window crashes the office.
- Messages (part of an array, merged cells) are native Qt windows. `Toolkit` does not see them and no program can close them, so the
  causes are checked beforehand; the time limit is the last resort.
- `SolverSettings.solve()` without a model crashes, and reading `ColumnDescriptions` of a whole sheet hangs. `calc_uno` forbids both.

## Macros

- A mistake in Basic, in the syntax or while running, opens a window. A separate headless office checks the syntax (about 1 s), and
  a wrapper with `On Error GoTo` catches the rest. `Erl` gives the line in the wrapper, so no line number is reported.
- A procedure without its `End Sub` swallows the checking function after it, and `getScript` ends with
  `ScriptFrameworkErrorException`. That is a mistake in the code; whether the check itself works is tried on an empty module first.
- `Standard.Module.Main` called from a workbook means the library of the office itself. The wrapper lives in the same library.
- An endless loop in Basic stops with `.uno:BasicStop`. In Python it does not.
- The office caches Python macros by file name, so code runs under a temporary name.
- `.xlsx` and `.xlsm` lose macros when saved from Calc, `.ods` keeps them.

## Undo of pictures, shapes, notes and conditional formats

- `DrawPage.add()` is not recorded. Shapes are made in a scratch workbook and pasted through a hidden view, which is one clean step.
- Finishing touches on something just inserted are made with the `UndoManager` locked. When recorded, undo crashed the office.
- A deleted note leaves its `CaptionShape` in the `DrawPage`. It is invisible and is not stored.
- A step that changed nothing leaves no trace, so after a failure the name of the top step is not enough to tell whose it is.
- The window of a note takes its size from the text and margins. The width of a popup picture is therefore made of margins.
- A color scale made with `createEntry` is empty, and filling it dereferences a null pointer (`ScColorScaleEntry::SetType`). Icon sets
  crash as well. Data bars work. None of them is recorded, so an ordinary rule goes in first; undo removes that one with the bars.
- `XConditionEntry.Type` of a colour scale is 5, not `ConditionEntryType.COLORSCALE` (1). Tell the entries apart by their properties.
- Page styles are not recorded. Print ranges and repeated rows are.
- `seekGoal` reads the wanted number the way the user would type it, with a decimal comma where that is usual.

## The question window

- Claude Desktop starts servers with only `HOME`, `PATH`, `USER`, `LOGNAME` and `SHELL`, and `kdialog` could not open. The variables of the
  screen are taken from the LibreOffice process that holds the pipe.
- The window takes the keyboard, and in `kdialog --warningyesno` Enter and Space press the first button. So the first one refuses (0),
  the second allows (1), Esc and closing give 2.
- `kdialog` also returns 1 for arguments it does not understand, at once and with a message. An answer counts only after 0.7 s and
  without such a message. A lost screen gives 255, a signal a negative number.
- The icons on the buttons would mislead; `src/calc_mcp/dialog/kdeglobals` turns them off for this window.

## Windows (10 22H2, LibreOffice 26.8.4)

- When the office ends during a call, the error is not always `DisposedException`; it can be `UnknownPropertyException: cannot get value Sheets`. So after
  any unexpected error `bridge.py` asks whether the office still answers.
- On a busy computer the first call of a new connection ended with "bridge disposed during call" several times in a row, while the office lived on. We could not
  bring it about on purpose (28 of 28 connections right after a start were fine), so `Link` simply tries for three seconds.
- `ooSetupConnectionURL` works as on Linux. The pipe is `\\.\pipe\OSL_PIPE_<SID of the account>_<name>`, and no port is open. Before
  connecting, the server asks Windows which process holds the other end and refuses one of another account. That needs one connection
  which is closed at once; the office does not mind.
- `sys.executable` in the Python of LibreOffice is the folder `python-core-3.13.x`. `program\python.exe` is a wrapper that sets `PYTHONHOME`,
  `PYTHONPATH`, `UNO_PATH` and starts the real one, so ending it alone leaves the real one running. With `-I`, `uno` is not found.
- `soffice.exe` as well only starts `soffice.bin`; `taskkill /T` ends both.
- `calc_png_Export` draws the first printed page with 96 dots per inch. `PixelWidth` changes the size of the picture but not of what is in it, so
  `snapshot.py` scales the page. Without print ranges it draws the first sheet whatever is selected.
- `GraphicProvider.storeGraphic` writes nothing into a `SequenceOutputStream` and ignores the wanted size for a PDF.
- The mark "read-only" belongs to the file, not to its name: a hard link to such a file cannot be removed. A version gets it only at the end.
- `os.open` without `O_BINARY` turns `\n` into `\r\n`, which would break the hashes of the history.
- Typing while Claude writes, one undo step for a write and a hundred writes in a row work the same as on Linux.
