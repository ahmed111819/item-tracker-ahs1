"""Persist an Amazon cooldown and recheck one search before resuming scans."""

import argparse
import asyncio
import gzip
import json
import os
from pathlib import Path
from time import time
from urllib.parse import urlsplit

from fast_search_fetch import fetch_search_page
from retry_policy import random_rest_seconds
from search_retry_rounds import retry_deadline


STATE_ID = "fast-test-amazon-recovery"
AMAZON_HOME = "https://www.amazon.sa/"
PROBE_URL = (
    "https://www.amazon.sa/s?i=grocery"
    "&rh=n%3A16636903031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031"
    "&s=price-asc-rank&dc&fs=true&page=1"
)


def read_cooldown():
    from postgres_storage import _connect

    with _connect(connect_timeout=8, retry_connection=False) as conn:
        conn.execute("SET LOCAL statement_timeout = '8s'")
        row = conn.execute("SELECT payload_gzip FROM public.bot_state WHERE bot_id = %s", (STATE_ID,)).fetchone()
    return json.loads(gzip.decompress(row["payload_gzip"]))["retry_at"] if row else 0


def write_cooldown(retry_at):
    from postgres_storage import _connect

    packed = gzip.compress(json.dumps({"retry_at": retry_at}).encode())
    with _connect(connect_timeout=8, retry_connection=False) as conn:
        conn.execute("SET LOCAL statement_timeout = '8s'")
        conn.execute(
            """INSERT INTO public.bot_state (bot_id, payload_gzip, updated_at) VALUES (%s, %b, now())
               ON CONFLICT (bot_id) DO UPDATE SET payload_gzip = EXCLUDED.payload_gzip, updated_at = now()""",
            (STATE_ID, packed),
        )


def emit_cooldown(retry_at):
    output = os.getenv("GITHUB_OUTPUT")
    if output:
        with Path(output).open("a", encoding="utf-8") as stream:
            # A long server cooldown rolls through bounded rest jobs. The persisted
            # full deadline prevents any Amazon request until it has really elapsed.
            stream.write(f"amazon_retry_at={min(retry_at, int(time()) + 900)}\n")
    print(f"Amazon recovery is paused until Unix time {retry_at}.", flush=True)


async def probe_page(page):
    home = await page.goto(AMAZON_HOME, wait_until="domcontentloaded", timeout=20000)
    if home is None or home.status != 200:
        return (home.status, 0, home.headers.get("retry-after")) if home else (None, 0, None)
    title = (await page.title()).lower()
    if any(marker in title for marker in ("captcha", "robot check", "access denied", "نعتذر", "sorry")):
        return home.status, 0, home.headers.get("retry-after")

    result = await fetch_search_page(page, PROBE_URL)
    if result is None:
        return None, 0, None
    cards = sum(bool(card.get("asin")) for card in result["cards"])
    return result["status"], cards, result.get("retry_after")


async def probe_search():
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("AMAZON_BROWSER_CHANNEL") or None)
        try:
            page = await browser.new_page(locale="en-US", timezone_id="Asia/Riyadh")

            async def probe_requests_only(route):
                request = route.request
                document = (request.resource_type == "document" and request.frame == page.main_frame
                            and urlsplit(request.url).netloc == "www.amazon.sa")
                if document or request.url == PROBE_URL:
                    await route.continue_()
                else:
                    await route.abort()

            await page.route("**/*", probe_requests_only)
            return await probe_page(page)
        finally:
            await browser.close()


async def check_recovery(retry_at, probe, *, now=time):
    if not retry_at or retry_at > now():
        return retry_at
    try:
        status, cards, header = await probe()
        print(f"Amazon recovery probe: HTTP {status}, {cards} product cards.", flush=True)
        if status == 200 and cards:
            return 0
    except Exception as error:
        print(f"Amazon recovery probe failed ({type(error).__name__}).", flush=True)
        header = None
    current = now()
    return max(int(current) + random_rest_seconds(), retry_deadline(header, current))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--remember", type=Path)
    args = parser.parse_args()
    if args.remember is not None:
        deadlines = (int(path.name.removeprefix("retry-after-")) for path in args.remember.glob("retry-after-*"))
        retry_at = max(int(time()) + random_rest_seconds(), max(deadlines, default=0))
        emit_cooldown(retry_at)
        write_cooldown(retry_at)
        return

    previous = read_cooldown()
    result = asyncio.run(check_recovery(previous, probe_search))
    if result != previous:
        write_cooldown(result)
    if result:
        emit_cooldown(result)
        raise SystemExit("Amazon recovery has not succeeded; scanners were not started.")


if __name__ == "__main__":
    main()
