"""Coordinate deferred Amazon search retries across the experimental scanners."""

import asyncio
import os
from pathlib import Path


MAX_SEARCH_ATTEMPTS = 4
RETRY_ROUND_DELAYS = (30, 60, 120)
SCANNER_IDS = ("fast-test-bot1", "fast-test-bot2", "fast-test-bot3")


def mark_scan_phase(bot_id, phase):
    directory = os.getenv("FAST_SCAN_PHASE_DIR")
    if directory:
        (Path(directory) / f"{bot_id}.{phase}").touch()


async def wait_for_first_passes():
    directory = os.getenv("FAST_SCAN_PHASE_DIR")
    if directory:
        paths = [Path(directory) / f"{bot_id}.ready" for bot_id in SCANNER_IDS]
        while not all(path.exists() for path in paths):
            await asyncio.sleep(1)


async def retry_unfinished_searches(jobs, is_deferred, run_round):
    """Give each deferred link at most three more passes, after discovery."""
    for attempt, delay in enumerate(RETRY_ROUND_DELAYS, start=2):
        pending = [job for job in jobs if is_deferred(job)]
        if not pending:
            break
        print(f"Waiting {delay}s before search attempt {attempt}/{MAX_SEARCH_ATTEMPTS} for {len(pending)} deferred links.")
        await asyncio.sleep(delay)
        await run_round(pending, attempt)
