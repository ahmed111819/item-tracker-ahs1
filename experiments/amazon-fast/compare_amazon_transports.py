"""Compare Amazon fetch and navigation on one runner, without repeated failures."""
import asyncio
import json
from time import perf_counter

from playwright.async_api import async_playwright
from fast_search_fetch import fetch_search_page
from fast_search_probe import DEFAULT_URL, page_url
from one_time_fetch_diagnostic import HOME, is_accepted_response, ResponseText, redact_body

CARD = '[data-component-type="s-search-result"][data-asin]:not([data-asin=""])'


async def observe(response, method, number, cards, started):
    headers = response.headers if response else {}
    detail = ResponseText()
    raw = ""
    if response is not None and (response.status != 200 or not cards):
        raw = (await response.text())[:300000]
        detail.feed(raw)
    title = redact_body(" ".join(detail.title))
    body = redact_body(" ".join(detail.parts))
    print("COMPARE " + json.dumps({
        "method": method, "page": number, "status": response.status if response else None,
        "cards": len(cards), "title": title, "error_body": body,
        "headers": {k: headers[k] for k in ("server", "x-cache", "via", "retry-after", "content-type", "x-amzn-waf-action") if k in headers},
        "waf_script_marker": any(t in raw.lower() for t in ("awswaf.com", "challenge.js", "awschallenge")),
        "seconds": round(perf_counter() - started, 2),
    }, ensure_ascii=False), flush=True)
    return bool(response and response.status == 200 and cards)


async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        try:
            context = await browser.new_context(locale="en-US", timezone_id="Asia/Riyadh")
            async def block_assets(route):
                if route.request.resource_type in {"image", "font", "media"}:
                    await route.abort()
                else:
                    await route.continue_()
            await context.route("**/*", block_assets)
            session = await context.new_page()
            navigation = await context.new_page()
            started = perf_counter()
            home = await session.goto(HOME, wait_until="domcontentloaded", timeout=20000)
            if home is None or home.status != 200:
                await observe(home, "home", 0, [], started)
                return
            for number in (1, 2):
                url = page_url(DEFAULT_URL, number)
                started = perf_counter()
                async with session.expect_response(lambda r: is_accepted_response(r, url), timeout=22000) as info:
                    fetched = await fetch_search_page(session, url)
                fetch_cards = [c["asin"] for c in (fetched or {}).get("cards", []) if c.get("asin")]
                if not await observe(await info.value, "fetch", number, fetch_cards, started):
                    return
                await asyncio.sleep(3)
                started = perf_counter()
                response = await navigation.goto(url, wait_until="domcontentloaded", timeout=20000)
                navigation_cards = []
                if response and response.status == 200:
                    navigation_cards = await navigation.locator(CARD).evaluate_all("cards => cards.map(card => card.dataset.asin)")
                if not await observe(response, "navigation", number, navigation_cards, started):
                    return
                print(f"COMPARE overlap page {number}: {len(set(fetch_cards) & set(navigation_cards))}", flush=True)
                await asyncio.sleep(3)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
