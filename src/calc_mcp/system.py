"""What differs between operating systems. linux.py and windows.py offer the same names, the rest of the code takes them from here."""
import sys

if sys.platform == "win32":
    from .windows import *  # noqa: F403
else:
    from .linux import *  # noqa: F403
