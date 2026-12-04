"""Compare category search cards returned by browser fetch and normal navigation."""

import asyncio
import os
from time import perf_counter

from playwright.async_api import Error, async_playwright

from fast_search_fetch import fetch_search_page


CATEGORY_NODES = ("16966424031", "16966426031", "16966428031")
CARD_SELECTOR = '[data-component-type="s-search-result"][data-asin]'


async def compare_categories(context, search_page):
    navigation = await context.new_page()
    all_match = True
    for node in CATEGORY_NODES:
        previous = None
        for number in (1, 2):
            url = f"https://www.amazon.sa/b?node={node}"
            if number == 2:
                url += "&page=2"
            started = perf_counter()
            try:
                snapshot = await fetch_search_page(search_page, url, category_nodes=CATEGORY_NODES)
                fast_seconds = perf_counter() - started
                if not snapshot or snapshot["status"] != 200:
                    status = snapshot["status"] if snapshot else "unsupported"
                    print(f"Category {node} page {number}: fetch HTTP {status} in {fast_seconds:.2f}s", flush=True)
                    all_match = False
                    continue

                fast = [card["asin"] for card in snapshot["cards"] if card["asin"]]
                priced = sum(bool(card["price_text"]) for card in snapshot["cards"] if card["asin"])
                started = perf_counter()
                response = await navigation.goto(url, wait_until="domcontentloaded", timeout=20000)
                status = response.status if response else None
                visible = []
                if status == 200:
                    cards = navigation.locator(CARD_SELECTOR)
                    await cards.first.wait_for(state="attached", timeout=5000)
                    visible = await cards.evaluate_all(
                        "cards => cards.map(card => card.dataset.asin).filter(Boolean)"
                    )
                nav_seconds = perf_counter() - started
                matches = bool(fast) and fast == visible and fast != previous
                same_products = len(set(fast) & set(visible))
                print(
                    f"Category {node} page {number}: fetch {len(fast)} cards ({priced} priced) "
                    f"in {fast_seconds:.2f}s; navigation HTTP {status}, {len(visible)} cards "
                    f"in {nav_seconds:.2f}s; {same_products} common ASINs; match={matches}",
                    flush=True,
                )
                all_match = all_match and matches
                previous = fast
            except Error as error:
                print(f"Category {node} page {number}: browser {type(error).__name__}", flush=True)
                all_match = False
    if not all_match:
        raise RuntimeError("One or more category pages could not be verified.")


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("AMAZON_BROWSER_CHANNEL") or None)
        try:
            context = await browser.new_context(locale="en-US", timezone_id="Asia/Riyadh")

            async def skip_assets(route):
                if route.request.resource_type in {"image", "font", "media"}:
                    await route.abort()
                else:
                    await route.continue_()

            await context.route("**/*", skip_assets)
            search_page = await context.new_page()
            home = await search_page.goto("https://www.amazon.sa/", wait_until="domcontentloaded", timeout=30000)
            if home is None or not home.ok:
                raise RuntimeError(f"Amazon home returned HTTP {home.status if home else '?'}")
            await compare_categories(context, search_page)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
