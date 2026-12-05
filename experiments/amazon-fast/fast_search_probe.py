"""Export a short Amazon search sample without bot state or notifications."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
from pathlib import Path
from time import perf_counter, time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fast_search_fetch import fetch_search_page
from retry_policy import MAX_ATTEMPTS, RETRY_DELAYS_SECONDS
from search_retry_rounds import retry_deadline


DEFAULT_URL = (
    "https://www.amazon.sa/s?i=grocery"
    "&rh=n%3A16636903031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031"
    "&s=price-asc-rank&dc&fs=true"
)
FIELDS = ("page", "asin", "title", "product_url", "image_url", "price_text",
          "reference_price_text", "offer_text", "amazon_now")


def page_url(search, number):
    parts = urlsplit(search)
    parameters = [(name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)
                  if name not in {"page", "qid", "xpid", "ref", "ref_"}]
    parameters.append(("page", str(number)))
    return urlunsplit(parts._replace(query=urlencode(parameters), fragment=""))


class ProbeAccessDenied(RuntimeError):
    """Amazon explicitly refused or challenged the request."""


def is_access_denied(response):
    path = urlsplit(response.get("url", "")).path.lower()
    title = response.get("title", "").lower()
    return (
        response["status"] in {401, 403}
        or response.get("waf_action", "").lower() in {"captcha", "challenge"}
        or path.startswith(("/errors/validatecaptcha", "/ap/signin"))
        or any(marker in title for marker in ("captcha", "robot check", "access denied"))
    )


async def request_probe_page(request, label, *, validate=None, retry_errors=()):
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = await asyncio.wait_for(request(), timeout=30)
        except TimeoutError:
            failure = "timed out"
            retry_after = None
        except retry_errors as error:
            failure = f"failed ({type(error).__name__})"
            retry_after = None
        else:
            if response and is_access_denied(response):
                raise ProbeAccessDenied(f"{label} returned HTTP {response['status']} with access denied or challenged")
            status = response["status"] if response else None
            failure = f"returned HTTP {status if status is not None else '?'}"
            if status == 200:
                failure = validate(response) if validate else None
                if not failure:
                    return response
            retry_after = response.get("retry_after") if response else None

        if attempt == MAX_ATTEMPTS:
            raise RuntimeError(f"{label} {failure} (attempt {attempt}/{MAX_ATTEMPTS})")
        now = int(time())
        delay = max(RETRY_DELAYS_SECONDS[attempt - 1], retry_deadline(retry_after, now) - now)
        print(f"{label} {failure} (attempt {attempt}/{MAX_ATTEMPTS}); retrying in {delay}s.", flush=True)
        await asyncio.sleep(delay)


async def navigate_probe_page(page, url):
    response = await page.goto(url, wait_until="domcontentloaded", timeout=0)
    if response is None:
        return None
    return {
        "status": response.status,
        "url": page.url,
        "title": await page.title() if response.status in {200, 202} else "",
        "retry_after": response.headers.get("retry-after"),
        "waf_action": response.headers.get("x-amzn-waf-action", ""),
    }


async def open_home(page):
    return await navigate_probe_page(page, "https://www.amazon.sa/")


def first_page_failure(response):
    if not any(card["asin"] and card["title"] for card in response["cards"]):
        return "contained no product cards"


async def run_probe(args):
    from playwright.async_api import Error, async_playwright

    with Path(args.output).open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS)
        writer.writeheader()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=not args.visible, **({"channel": args.channel} if args.channel else {})
            )
            try:
                context = await browser.new_context(locale="ar-SA", timezone_id="Asia/Riyadh")
                page = await context.new_page()
                start = await request_probe_page(lambda: open_home(page), "Amazon home", retry_errors=(Error,))
                print(f"Amazon home: HTTP {start['status']}", flush=True)
                started = perf_counter()
                seen = set()
                for number in range(1, args.pages + 1):
                    page_started = perf_counter()
                    url = page_url(args.url, number)
                    response = await request_probe_page(
                        lambda: fetch_search_page(page, url), f"Page {number}",
                        validate=first_page_failure if number == 1 else None, retry_errors=(Error,),
                    )
                    cards = [card for card in response["cards"] if card["asin"] and card["title"]]
                    print(f"Page {number}: {len(cards)} products in {perf_counter() - page_started:.2f}s", flush=True)
                    signature = frozenset(card["asin"] for card in cards)
                    if not signature or signature in seen:
                        break
                    seen.add(signature)
                    for card in cards:
                        if not card["price_text"]:
                            continue
                        writer.writerow({
                            **{key: card[key] for key in ("asin", "title", "image_url", "price_text", "reference_price_text")},
                            "page": number,
                            "product_url": f"https://www.amazon.sa/dp/{card['asin']}",
                            "offer_text": card["text"],
                            "amazon_now": json.dumps(card["amazon_now"], ensure_ascii=False),
                        })
                    output.flush()
                    if response["next_disabled"]:
                        break
                print(f"Scan time: {perf_counter() - started:.2f}s")
            finally:
                await browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--pages", type=int, default=5)
    parser.add_argument("--output", default="fast-search-probe.csv")
    parser.add_argument("--visible", action="store_true")
    parser.add_argument("--channel", choices=("chrome", "msedge"),
                        default=os.getenv("AMAZON_BROWSER_CHANNEL") or None)
    args = parser.parse_args()
    target = urlsplit(args.url)
    if target.scheme != "https" or target.netloc != "www.amazon.sa" or target.path.rstrip("/") != "/s":
        parser.error("--url must be an https://www.amazon.sa/s search URL")
    if not 1 <= args.pages <= 200:
        parser.error("--pages must be between 1 and 200")
    asyncio.run(run_probe(args))


if __name__ == "__main__":
    main()
