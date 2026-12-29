"""Interrupt just this test child, including when invoked via a Windows venv launcher."""

import _thread
import os
import runpy
import sys
import threading
import time
from pathlib import Path


def watch(stop: Path):
    # No console-wide events or signals to other processes. If pytest goes
    # away, never leave this fixture's listener running beyond the test.
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if stop.exists():
            _thread.interrupt_main()
            # A blocked reader wakes on the next 10-second SSE heartbeat.
            time.sleep(20)
            break
        time.sleep(0.05)
    os._exit(124)


if __name__ == "__main__":
    marker = Path(sys.argv.pop(1))
    threading.Thread(target=watch, args=(marker,), daemon=True).start()
    runpy.run_module("acp_gateway", run_name="__main__", alter_sys=True)
