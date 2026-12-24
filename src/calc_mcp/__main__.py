from __future__ import annotations

import logging
import os
import signal
import sys
import threading


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s calc-mcp %(levelname)s %(message)s")
    from .server import mcp, office, watch
    stop = threading.Event()

    def leave(*_):
        """Asked to end: finish the change in progress first."""
        def finish():
            stop.set()
            office.drain()
            os._exit(0)
        threading.Thread(target=finish, daemon=True).start()

    signal.signal(signal.SIGTERM, leave)
    threading.Thread(target=watch, args=(stop,), daemon=True, name="history").start()
    try:
        mcp.run()            # stdio; stdout carries only the protocol
    finally:
        stop.set()
        office.drain()


if __name__ == "__main__":
    main()
