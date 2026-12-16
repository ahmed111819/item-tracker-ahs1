import asyncio
import json
from playwright.async_api import async_playwright
from fast_search_fetch import fetch_search_page
from search_assignment import EXTRA_SEARCHES
from deal_parser_v2 import parse_price, extract_reference_price, classify_deals
from deal_offer_rules import select_qualifying_offer


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True,
                                          args=["--no-sandbox","--disable-dev-shm-usage"])
        context = await browser.new_context(locale="en-US", timezone_id="Asia/Riyadh",
            viewport={"width":1920,"height":1080}, extra_http_headers={"Accept-Language":"en-US,en;q=0.9"})

        async def block_heavy_assets(route):
            if route.request.resource_type in {"image", "font", "media"}:
                await route.abort()
            else:
                await route.continue_()

        await context.route("**/*", block_heavy_assets)
        page = await context.new_page()
        try:
            home = await page.goto("https://www.amazon.sa/",wait_until="domcontentloaded",timeout=60000)
            print("Home",home.status)
            if home.status != 200:
                return
            url = EXTRA_SEARCHES["fast-test-bot3"]
            for suffix in ("&page=5", "&page=4", "&page=6"):
                result = await fetch_search_page(page,url+suffix)
                print("Beauty",suffix,result["status"],len(result["cards"]))
                if result["status"] != 200 or not result["cards"]:
                    return
                for card in result["cards"]:
                    if card["asin"] != "B0CVQS9NK4":
                        continue
                    price = parse_price(card["price_text"])
                    reference = extract_reference_price(card["text"],price,card["reference_price_text"])
                    deals = classify_deals(current_price=price, reference_price=reference,
                                           card_text=card["text"], regular_price_verified=price is not None)
                    fields = {k:card[k] for k in ("asin","raw_card","text","price_text","reference_price_text","labels")}
                    fields["deals"] = deals
                    fields["selected"] = select_qualifying_offer(deals,30,30)
                    print("CARD_DATA",json.dumps(fields,ensure_ascii=True))
                    return
            print("Target absent from sampled pages.")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
