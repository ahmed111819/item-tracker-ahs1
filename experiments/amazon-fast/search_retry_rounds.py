"""Coordinate deferred Amazon search retries across the experimental scanners."""

import asyncio
import os
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path
from time import time


MAX_SEARCH_ATTEMPTS = 4
RETRY_ROUND_DELAYS = (30, 60, 120)
SCANNER_IDS = ("fast-test-bot1", "fast-test-bot2", "fast-test-bot3")
ACCESS_DENIAL_LIMIT = 3
ACCESS_DENIED = "AMAZON_ACCESS_DENIED"
ACCESS_PAUSED = "AMAZON_ACCESS_PAUSED"
AMAZON_APOLOGY = "AMAZON_APOLOGY_PAGE"
SERVICE_PAUSED = "AMAZON_SERVICE_PAUSED"
UNAVAILABLE_WINDOW = 60
UNAVAILABLE_LIMIT = 3


def retry_deadline(header, now):
    if not header:
        return 0
    try:
        seconds = int(header)
        return int(now) + seconds + 1 if seconds >= 0 else 0
    except ValueError:
        try:
            parsed = parsedate_to_datetime(header)
            return max(0, int(parsed.timestamp())) if parsed.tzinfo else 0
        except (ValueError, OverflowError, TypeError):
            return 0


def is_amazon_apology(status, count, title, body):
    if status != 200 or count != 0:
        return False
    title = title.strip().lower().rstrip(".! ")
    if title not in {"نعتذر", "sorry", "sorry! something went wrong"}:
        return False
    return not any(marker in body.lower() for marker in (
        "robot check", "captcha", "automated access", "request was throttled",
    ))


class AccessDenials:
    """Stop testing denied links and share a run-wide stop across scanners."""

    def __init__(self):
        directory = os.getenv("FAST_SCAN_PHASE_DIR")
        self.directory = Path(directory) if directory else None
        self.denied = set()
        self.paused = False
        self.unavailable = {}
        self.service_paused = False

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

    def record_unavailable(self, search_url, retry_after):
        now = time()
        key = sha256(search_url.encode("utf-8")).hexdigest()
        deadline = retry_deadline(retry_after, now)
        if self.directory:
            (self.directory / f"unavailable-{key}").touch()
            count = sum(path.stat().st_mtime >= now - UNAVAILABLE_WINDOW
                        for path in self.directory.glob("unavailable-*"))
            if deadline > now:
                (self.directory / f"retry-after-{deadline}").touch()
        else:
            self.unavailable = {link: at for link, at in self.unavailable.items() if at >= now - UNAVAILABLE_WINDOW}
            self.unavailable[key] = now
            count = len(self.unavailable)
        if (count >= UNAVAILABLE_LIMIT or deadline > now) and not self.service_is_paused():
            self.service_paused = True
            if self.directory:
                (self.directory / "service-paused").touch()
            print(f"Amazon HTTP 503 on {count} different link(s) within 60s; pausing new requests. "
                  f"Retry-After deadline: {deadline or 'absent'}.", flush=True)
        return self.service_is_paused()

    def service_is_paused(self):
        if not self.service_paused and self.directory:
            self.service_paused = (self.directory / "service-paused").exists()
        return self.service_paused

    def stopped(self):
        if not self.paused and self.directory:
            self.paused = (self.directory / "access-paused").exists()
        return self.paused or self.service_is_paused()

    def stop_reason(self, search_url):
        if search_url in self.denied:
            return ACCESS_DENIED
        if self.service_is_paused():
            return SERVICE_PAUSED
        if self.stopped():
            return SERVICE_PAUSED if self.service_is_paused() else ACCESS_PAUSED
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


async def retry_unfinished_searches(jobs, is_deferred, run_round, *, access_denials=None, is_apology=None):
    """Retry apology pages once, then apply the regular schedule to other failures."""
    apologies = [job for job in jobs if is_apology is not None and is_apology(job)]
    if apologies and not (access_denials and access_denials.stopped()):
        print(f"Retrying {len(apologies)} Amazon apology link(s) once after the first pass.")
        await run_round(apologies, 2)
    apology_jobs = set(apologies)
    for attempt, delay in enumerate(RETRY_ROUND_DELAYS, start=2):
        pending = [job for job in jobs if job not in apology_jobs and is_deferred(job)]
        if not pending or (access_denials and access_denials.stopped()):
            break
        print(f"Waiting {delay}s before search attempt {attempt}/{MAX_SEARCH_ATTEMPTS} for {len(pending)} deferred links.")
        if access_denials is None:
            await asyncio.sleep(delay)
        elif not await access_denials.wait_before_retry(delay):
            break
        await run_round(pending, attempt)
