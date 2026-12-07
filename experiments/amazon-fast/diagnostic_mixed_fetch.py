"""Scan the Amazon.sa grocery listing with the mixed fetching diagnostic."""

import asyncio
import re
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

import requests
from playwright.async_api import Error as BrowserError, async_playwright
from selectolax.lexbor import LexborHTMLParser

from retry_policy import RETRY_DELAYS_SECONDS, random_rest_seconds

HOME = "https://www.amazon.sa/"
TARGET = (
    HOME + "s?i=grocery"
    "&rh=n%3A16636903031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031"
    "&s=price-asc-rank&dc&fs=true"
)
MAX_PAGES = 200
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
CARDS = '[data-component-type="s-search-result"][data-asin]'
BROWSER_FETCH = """async (url) => {
    const response = await fetch(url, {signal: AbortSignal.timeout(20000)});
    return [
        response.status, response.url, response.headers.get("retry-after"),
        response.headers.get("x-amzn-waf-action"), await response.text(),
    ];
}"""


class Page(NamedTuple):
    number: int | None
    products: set[str]
    priced: int
    last: bool


class HaltRequests(Exception):
    """The response calls for stopping this diagnostic."""


def check_access(status, url, retry_after, action, dom):
    if status in {401, 403, 429}:
        raise HaltRequests(f"HTTP {status}")
    if status == 503 and retry_after:
        raise HaltRequests(f"HTTP 503 with Retry-After={retry_after!r}")
    title_node = dom.css_first("title")
    title = title_node.text(strip=True).lower() if title_node else ""
    path = urlsplit(url).path.lower()
    challenge = dom.css_first('form[action*="validateCaptcha"], input#captchacharacters')
    if (
        (action or "").lower() in {"captcha", "challenge", "block"}
        or path.startswith(("/errors/validatecaptcha", "/ap/signin"))
        or any(marker in title for marker in ("captcha", "robot check", "access denied"))
        or challenge is not None
    ):
        raise HaltRequests("Amazon access challenge or denial")


def parse(response, expected, method):
    status, url, retry_after, action, html = response
    print(
        f"RESULT page={expected} method={method} HTTP={status} "
        f"retry_after={retry_after!r} body_bytes={len(html.encode('utf-8') if isinstance(html, str) else html)}",
        flush=True,
    )
    dom = LexborHTMLParser(html)
    check_access(status, url, retry_after, action, dom)
    if status != 200:
        return None

    selected = dom.css_first(".s-pagination-selected")
    match = re.search(r"\d+", selected.text(strip=True).translate(DIGITS)) if selected else None
    actual = int(match.group()) if match else None
    products = {}
    for card in dom.css(CARDS):
        asin = card.attributes["data-asin"]
        title = card.css_first("h2")
        if asin and title and title.text(strip=True):
            price = card.css_first(".a-price:not(.a-text-price) .a-offscreen")
            products[asin] = bool(price and price.text(strip=True))
    print(
        f"RESULT page={expected} method={method} selected={actual} "
        f"products={len(products)} priced={sum(products.values())}",
        flush=True,
    )
    if (actual != expected and (actual is not None or expected != 1)) or not any(products.values()):
        return None

    next_link = dom.css_first(".s-pagination-next")
    last = next_link is not None and (
        "s-pagination-disabled" in next_link.attributes.get("class", "").split()
        or next_link.attributes.get("aria-disabled") == "true"
    )
    return Page(actual, set(products), sum(products.values()), last)


async def scan(read, sleep=asyncio.sleep):
    previous_page = set()
    seen = set()
    chrome_remaining = 0
    rested_for_page = False

    async def attempt(number, method, round_number):
        print(f"RESULT attempt page={number} method={method} round={round_number}", flush=True)
        page = await read(number, method)
        return page if page and page.products != previous_page else None

    number = 1
    while number <= MAX_PAGES:
        methods = ("chrome",) if chrome_remaining else ("get", "fetch")
        while True:
            accepted = None
            for index, delay in enumerate((0, *RETRY_DELAYS_SECONDS), 1):
                if delay:
                    await sleep(delay)
                for method in methods:
                    accepted = await attempt(number, method, index)
                    if accepted:
                        break
                if accepted:
                    break
            if accepted or methods == ("chrome",):
                break
            print(f"RESULT switching to Chrome for two consecutive pages from page {number}", flush=True)
            methods = ("chrome",)
            chrome_remaining = 2

        if not accepted:
            if rested_for_page:
                print(
                    f"RESULT incomplete: page={number} remained unconfirmed after cooldown; "
                    f"pages_confirmed={number - 1} unique={len(seen)}",
                    flush=True,
                )
                return
            rest = random_rest_seconds()
            print(
                f"RESULT resting {rest}s after exhausting requests for page={number}; "
                f"pages_confirmed={number - 1} unique={len(seen)}",
                flush=True,
            )
            rested_for_page = True
            await sleep(rest)
            continue

        rested_for_page = False

        new = accepted.products - seen
        print(
            f"RESULT accepted page={number} method={method} "
            f"products={len(accepted.products)} priced={accepted.priced} new={len(new)} "
            f"unique={len(seen | accepted.products)}",
            flush=True,
        )
        previous_page = accepted.products
        seen.update(accepted.products)
        if chrome_remaining:
            chrome_remaining -= 1
            if not chrome_remaining:
                print("RESULT two Chrome pages confirmed; resuming GET/fetch", flush=True)
        if accepted.last:
            print(f"RESULT Amazon marked page {number} as the last page; unique={len(seen)}", flush=True)
            return
        number += 1
        if number <= MAX_PAGES:
            await sleep(2)
    print(f"RESULT page safety limit reached; pages_confirmed={MAX_PAGES} unique={len(seen)}", flush=True)


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            context = await browser.new_context(locale="en-US", timezone_id="Asia/Riyadh")

            async def route_requests(route):
                request = route.request
                parsed = urlsplit(request.url)
                if parsed.scheme == "https" and parsed.hostname == "www.amazon.sa" and (
                    request.resource_type in {"document", "fetch"}
                ):
                    await route.continue_()
                else:
                    await route.abort()

            await context.route("**/*", route_requests)
            fetch_tab = await context.new_page()
            chrome_tab = await context.new_page()
            fetch_ready = False

            async def navigation(tab, url):
                r = await tab.goto(url, wait_until="domcontentloaded", timeout=25000)
                if r is None:
                    return None
                h = r.headers
                return (r.status, r.url, h.get("retry-after"), h.get("x-amzn-waf-action"), await r.body())

            with requests.Session() as session:
                def get(url):
                    r = session.get(url, timeout=(10, 25), allow_redirects=False)
                    final = urljoin(r.url, r.headers.get("Location", "")) if r.is_redirect else r.url
                    return (r.status_code, final, r.headers.get("retry-after"),
                            r.headers.get("x-amzn-waf-action"), r.content)

                async def read(number, method):
                    nonlocal fetch_ready
                    url = TARGET if number == 1 else f"{TARGET}&page={number}"
                    try:
                        if method == "get":
                            response = await asyncio.to_thread(get, url)
                        elif method == "chrome":
                            response = await navigation(chrome_tab, url)
                        else:
                            if not fetch_ready:
                                home = await navigation(fetch_tab, HOME)
                                if home is None:
                                    print("RESULT browser fetch setup: no home response", flush=True)
                                    return None
                                status, final, retry_after, action, html = home
                                check_access(status, final, retry_after, action, LexborHTMLParser(html))
                                if status != 200 or urlsplit(final).hostname != "www.amazon.sa":
                                    print(f"RESULT browser fetch setup: home HTTP={status}", flush=True)
                                    return None
                                fetch_ready = True
                            response = await fetch_tab.evaluate(BROWSER_FETCH, url)
                    except (requests.RequestException, BrowserError, TimeoutError) as error:
                        print(f"RESULT page={number} method={method} error={type(error).__name__}", flush=True)
                        return None
                    if response is None:
                        print(f"RESULT page={number} method={method} response=none", flush=True)
                        return None
                    return parse(response, number, method)

                try:
                    await scan(read)
                except HaltRequests as reason:
                    print(f"RESULT requests stopped: {reason}", flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
