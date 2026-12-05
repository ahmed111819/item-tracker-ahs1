"""Read-only check of the homepage-then-search sequence."""
import asyncio
import json
from contextlib import suppress
from time import perf_counter

from playwright.async_api import TimeoutError, async_playwright
from fast_search_fetch import fetch_search_page
from fast_search_probe import DEFAULT_URL, page_url
from one_time_fetch_diagnostic import HOME, ResponseText, is_accepted_response, redact_body


CARDS = '[data-component-type="s-search-result"][data-asin]:not([data-asin=""])'
HEADERS = ("server", "x-cache", "retry-after", "content-type", "x-amzn-waf-action")


def permitted(response):
    return response is not None and response.status == 200 and not response.headers.get("x-amzn-waf-action")


async def show(stage, response, started, cards=None):
    headers = response.headers if response else {}
    parsed = ResponseText()
    if response is not None and (not permitted(response) or cards == 0):
        with suppress(Exception):
            parsed.feed((await response.text())[:300000])
    print("HOME_TRIAL " + json.dumps({
        "stage": stage, "status": response.status if response else None, "cards": cards,
        "title": redact_body(" ".join(parsed.title)), "excerpt": redact_body(" ".join(parsed.parts)),
        "headers": {key: headers[key] for key in HEADERS if key in headers},
        "seconds": round(perf_counter() - started, 2),
    }, ensure_ascii=False), flush=True)


async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        try:
            context = await browser.new_context(locale="en-US", timezone_id="Asia/Riyadh")
            async def block_heavy_assets(route):
                if route.request.resource_type in {"image", "font", "media"}:
                    await route.abort()
                else:
                    await route.continue_()
            await context.route("**/*", block_heavy_assets)
            page = await context.new_page()

            started = perf_counter()
            home = await page.goto(HOME, wait_until="commit", timeout=20000)
            await show("home_navigation", home, started)
            if not permitted(home):
                return
            await page.wait_for_load_state("domcontentloaded", timeout=20000)

            target = page_url(DEFAULT_URL, 1)
            started = perf_counter()
            search = await page.goto(target, wait_until="commit", timeout=20000)
            if not permitted(search):
                await show("search_navigation", search, started, 0)
                return
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
            with suppress(TimeoutError):
                await page.locator(CARDS).first.wait_for(state="attached", timeout=4000)
            rendered = await page.locator(CARDS).evaluate_all("nodes => nodes.map(node => node.dataset.asin)")
            await show("search_navigation", search, started, len(rendered))
            if not rendered:
                return

            started = perf_counter()
            async with page.expect_response(lambda r: is_accepted_response(r, target), timeout=22000) as info:
                result = await fetch_search_page(page, target)
            found = [card["asin"] for card in (result or {}).get("cards", []) if card.get("asin")]
            await show("search_fetch", await info.value, started, len(found))
            print(f"HOME_TRIAL overlap: {len(set(rendered).intersection(found))}", flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
