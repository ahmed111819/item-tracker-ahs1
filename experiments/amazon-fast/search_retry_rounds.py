"""Coordinate deferred Amazon search retries across the experimental scanners."""

import asyncio
import os
from hashlib import sha256
from pathlib import Path


MAX_SEARCH_ATTEMPTS = 4
RETRY_ROUND_DELAYS = (30, 60, 120)
SCANNER_IDS = ("fast-test-bot1", "fast-test-bot2", "fast-test-bot3")
ACCESS_DENIAL_LIMIT = 3
ACCESS_DENIED = "AMAZON_ACCESS_DENIED"
ACCESS_PAUSED = "AMAZON_ACCESS_PAUSED"


class AccessDenials:
    """Stop testing denied links and share a run-wide stop across scanners."""

    def __init__(self):
        directory = os.getenv("FAST_SCAN_PHASE_DIR")
        self.directory = Path(directory) if directory else None
        self.denied = set()
        self.paused = False

    def record(self, search_url):
        if search_url in self.denied:
            return
        self.denied.add(search_url)
        count = len(self.denied)
        if self.directory:
            key = sha256(search_url.encode("utf-8")).hexdigest()
            (self.directory / f"denied-{key}").touch()
            count = sum(1 for _ in self.directory.glob("denied-*"))
        if count >= ACCESS_DENIAL_LIMIT and not self.stopped():
            self.paused = True
            if self.directory:
                (self.directory / "access-paused").touch()
            print(f"Amazon returned HTTP 403 on {count} different links; pausing new requests for this run.")

    def stopped(self):
        if not self.paused and self.directory:
            self.paused = (self.directory / "access-paused").exists()
        return self.paused

    def stop_reason(self, search_url):
        if search_url in self.denied:
            return ACCESS_DENIED
        if self.stopped():
            return ACCESS_PAUSED
        return None

    async def wait_before_retry(self, seconds):
        deadline = asyncio.get_running_loop().time() + seconds
        while not self.stopped():
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return True
            await asyncio.sleep(min(1, remaining))
        return False


def mark_scan_phase(bot_id, phase):
    directory = os.getenv("FAST_SCAN_PHASE_DIR")
    if directory:
        (Path(directory) / f"{bot_id}.{phase}").touch()


async def wait_for_first_passes(*, access_denials=None):
    directory = os.getenv("FAST_SCAN_PHASE_DIR")
    if directory:
        paths = [Path(directory) / f"{bot_id}.ready" for bot_id in SCANNER_IDS]
        while not all(path.exists() for path in paths):
            if access_denials and access_denials.stopped():
                break
            await asyncio.sleep(1)


async def retry_unfinished_searches(jobs, is_deferred, run_round, *, access_denials=None):
    """Give each deferred link at most three more passes, after discovery."""
    for attempt, delay in enumerate(RETRY_ROUND_DELAYS, start=2):
        pending = [job for job in jobs if is_deferred(job)]
        if not pending or (access_denials and access_denials.stopped()):
            break
        print(f"Waiting {delay}s before search attempt {attempt}/{MAX_SEARCH_ATTEMPTS} for {len(pending)} deferred links.")
        if access_denials is None:
            await asyncio.sleep(delay)
        elif not await access_denials.wait_before_retry(delay):
            break
        await run_round(pending, attempt)
