"""
First Python code to run inside aloud.app (see macos/launcher.c).

Launched from Finder, the Dock or as a login item, the process has no
terminal: stdout/stderr go nowhere and every diagnostic print in the app is
lost. Send them to ~/Library/Logs/aloud.log instead (Console.app shows it
under Log Reports), and keep that file from growing without bound.
"""

import os
import runpy
import sys

# Contents/Resources, where the `app` package lives. Python would only add
# this itself when parsing argv, which the launcher turns off.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_LOG = os.path.expanduser("~/Library/Logs/aloud.log")
_MAX_LOG_BYTES = 2_000_000


def _redirect_output():
    os.makedirs(os.path.dirname(_LOG), exist_ok=True)
    try:
        if os.path.getsize(_LOG) > _MAX_LOG_BYTES:
            os.replace(_LOG, _LOG + ".1")
    except OSError:
        pass
    log = open(_LOG, "a", buffering=1, encoding="utf-8", errors="replace")
    # Point the real file descriptors at the log too, so output from C
    # libraries (PortAudio, MLX) lands there as well.
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    sys.stdout = sys.stderr = log


_SELFTEST = "--selftest" in sys.argv

if not _SELFTEST and (not sys.stdout or not sys.stdout.isatty()):
    _redirect_output()

import time  # noqa: E402

print(f"=== aloud {time.strftime('%Y-%m-%d %H:%M:%S')} "
      f"(pid {os.getpid()}, python {sys.version.split()[0]}) ===", flush=True)

sys.argv = [sys.argv[0]]
runpy.run_module("app.selftest" if _SELFTEST else "app.main",
                 run_name="__main__", alter_sys=True)
