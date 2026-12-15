"""Process-level watchdog for the Linux Actions runner."""
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def monitor(child, deadline):
    # The child writes only on actual scan progress or a scheduled rest.
    startup = time.monotonic() + 360
    try:
        while True:
            try:
                return child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                limit = float(deadline.read_text("ascii")) if deadline.exists() else startup
                if time.monotonic() > limit + 15:
                    print("Supervisor: scan deadline exceeded. Stopping tracker.", flush=True)
                    return 75
    finally:
        # Also reap browser descendants before starting another tracker.
        try:
            os.killpg(child.pid, signal.SIGTERM)
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        except ProcessLookupError:
            child.wait()
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=5)


def supervise(args):
    for attempt in range(3):
        with tempfile.TemporaryDirectory() as folder:
            deadline = Path(folder) / "deadline"
            child = subprocess.Popen(
                [sys.executable, "-u", "green_promotion_tracker.py", *args],
                start_new_session=True, env=dict(os.environ, GREEN_DEALS_DEADLINE=str(deadline)),
            )
            code = monitor(child, deadline)
        if code != 75 or "--continuous" not in args or attempt == 2:
            return code
        print("Supervisor: restarting from the saved round.", flush=True)
        time.sleep(5)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(supervise(sys.argv[1:]))
