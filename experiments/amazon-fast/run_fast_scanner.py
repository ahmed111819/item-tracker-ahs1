"""Launch one experimental scanner with a bounded pre-scan initialization."""

import os
import subprocess
import sys
import time
from pathlib import Path


from retry_policy import MAX_ATTEMPTS, RETRY_DELAYS_SECONDS


# Include time queued behind other scanners' PostgreSQL snapshot transfers.
STARTUP_TIMEOUT = 360
SHUTDOWN_TIMEOUT = 5


def wait_for_start(process, marker, bot_id):
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while not marker.exists():
        remaining = deadline - time.monotonic()
        if remaining <= 0 and not marker.exists():
            print(f"{bot_id}: scanner initialization exceeded {STARTUP_TIMEOUT}s; stopping the attempt.")
            process.terminate()
            try:
                process.wait(timeout=SHUTDOWN_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            return 1
        try:
            return process.wait(timeout=max(0, min(1, remaining)))
        except subprocess.TimeoutExpired:
            pass
    return process.wait()


def run_scanner(script, bot_id, directory):
    started = directory / f"{bot_id}.started"
    try:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            print(f"Starting {script} (attempt {attempt}/{MAX_ATTEMPTS})")
            with subprocess.Popen([sys.executable, "-u", script]) as process:
                status = wait_for_start(process, started, bot_id)
            if status == 0:
                return 0
            print(f"{script} exited with status {status}")
            if started.exists() or attempt == MAX_ATTEMPTS:
                return status
            delay = RETRY_DELAYS_SECONDS[attempt - 1]
            print(f"{bot_id}: waiting {delay}s before restarting initialization.")
            time.sleep(delay)
    finally:
        (directory / f"{bot_id}.ready").touch()


if __name__ == "__main__":
    script, bot_id = sys.argv[1:]
    sys.exit(run_scanner(script, bot_id, Path(os.environ["FAST_SCAN_PHASE_DIR"])))
