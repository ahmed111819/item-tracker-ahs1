"""Limited read-only search test in one incognito Chrome context."""
import asyncio
import json
from contextlib import suppress
from time import perf_counter

from playwright.async_api import async_playwright
from fast_search_fetch import fetch_search_page
from fast_search_probe import DEFAULT_URL, page_url
from one_time_fetch_diagnostic import HOME, ResponseText, is_accepted_response, redact_body
from search_assignment import SEARCH_TRANSFERS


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
            title = (await page.title()).lower()
            if any(marker in title for marker in ("captcha", "robot check", "access denied", "نعتذر", "sorry")):
                print("INCOGNITO: homepage presented an access interstitial.", flush=True)
                return

            searches = (("grocery", DEFAULT_URL), ("beauty", SEARCH_TRANSFERS[1][2]))
            for label, url in searches:
                for number in (1, 2):
                    target = page_url(url, number)
                    started = perf_counter()
                    async with page.expect_response(
                        lambda response: is_accepted_response(response, target), timeout=22000
                    ) as info:
                        result = await fetch_search_page(page, target)
                    response = await info.value
                    row = result or {}
                    cards = sum(bool(card.get("asin")) for card in row.get("cards", []))
                    await show(f"{label}_page_{number}", response, started, cards)
                    if not permitted(response):
                        return
                    body = f"{row.get('title', '')} {row.get('body', '')}".lower()
                    if any(marker in body for marker in (
                        "continue shopping", "تابع التسوق", "انقر فوق الزر", "captcha", "robot check",
                        "access denied", "automated access", "نعتذر", "sorry",
                    )):
                        print("INCOGNITO: the search presented an interstitial; stopping.", flush=True)
                        return
                    if not cards:
                        break
                    await asyncio.sleep(2)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
