"""Runs the tests on a Windows test machine. It types into the desktop, so never start it on a computer you work on. Writes one log for each run and a file `done`.

    "C:\\Program Files\\LibreOffice\\program\\python.exe" tests\\windows_run.py OUT PACKAGES[;MORE] [test files]
"""
import concurrent.futures
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ONE = """import os, site, sys
for d in os.environ["CALC_MCP_TEST_PACKAGES"].split(";"): site.addsitedir(d)
import pytest
sys.exit(pytest.main(sys.argv[1:]))
"""


def run(name: str, *args: str) -> int:
    start = time.monotonic()
    with open(OUT / f"{name}.log", "wb") as log:
        p = subprocess.Popen([PYTHON, "-c", ONE, *args, "--tb=short"], cwd=HERE.parent, env=ENV, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            code = p.wait(400)
        except subprocess.TimeoutExpired:
            code = -1
        subprocess.run([os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe"), "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    with open(OUT / "codes", "a") as f:
        f.write(f"{code} {name} {time.monotonic() - start:.0f}\n")
    return code


if __name__ == "__main__":
    import uno
    PYTHON = str(pathlib.Path(uno.__file__).with_name("python.exe"))
    OUT = pathlib.Path(sys.argv[1])
    OUT.mkdir(parents=True, exist_ok=True)
    ENV = dict(os.environ, CALC_MCP_TEST_DESKTOP="1", CALC_MCP_TEST_PACKAGES=os.path.expandvars(sys.argv[2]), PYTHONIOENCODING="utf-8")
    files = sys.argv[3:] or sorted(f"tests/{p.name}" for p in HERE.glob("test_*.py"))
    files.sort(key=lambda f: "attack" not in f)              # the long ones first
    with concurrent.futures.ThreadPoolExecutor(2) as pool:   # the machine has two cores
        list(pool.map(lambda f: run(pathlib.Path(f).stem, f, "--keyboard=none"), files))
    run("keyboard", *files, "--keyboard=only")               # alone: the desktop has one keyboard
    (OUT / "done").write_text("done")
