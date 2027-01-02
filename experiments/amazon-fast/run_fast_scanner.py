"""Launch one experimental scanner with a bounded pre-scan initialization."""

import os
import subprocess
import sys
import time
from pathlib import Path


from retry_policy import MAX_ATTEMPTS, RETRY_DELAYS_SECONDS


# Allow slow transfers to finish only while verified chunks keep arriving.
STARTUP_TIMEOUT = 360
MAX_STARTUP_SECONDS = 1200
SHUTDOWN_TIMEOUT = 5


def wait_for_start(process, marker, bot_id):
    started = time.monotonic()
    deadline = started + STARTUP_TIMEOUT
    progress = marker.with_suffix(".snapshot-progress")
    last_chunk = None
    while not marker.exists():
        current = time.monotonic()
        if progress.exists():
            stamp = progress.stat().st_mtime_ns
            if stamp != last_chunk:
                last_chunk = stamp
                deadline = min(started + MAX_STARTUP_SECONDS, current + STARTUP_TIMEOUT)
        remaining = deadline - current
        if remaining <= 0 and not marker.exists():
            print(f"{bot_id}: scanner initialization timed out after {current - started:.0f}s; stopping the attempt.")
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
            started.with_suffix(".snapshot-progress").unlink(missing_ok=True)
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
