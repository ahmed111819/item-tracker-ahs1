"""Exercise browser fetch and product parsing against a fixed local response."""

import asyncio
import os

from playwright.async_api import async_playwright

from fast_search_fetch import fetch_search_page


RESULTS = """<!doctype html><html><head><title>Results</title></head><body>
<div class="s-result-count">25-48 of 2000 results</div>
<div data-component-type="s-search-result" data-asin="B000000001">
  <h2>Test product</h2>
  <img class="s-image" src="https://m.media-amazon.com/images/I/example.jpg">
  <div data-cy="price-recipe">
    <span class="a-price"><span class="a-offscreen">2.50 SAR</span></span>
    <span class="a-price a-text-price"><span class="a-offscreen">3.95 SAR</span></span>
    <div>Prime Deal: Extra 20% off</div>
  </div>
  <div data-cy="multi-offer-display">
    <span>أمازون ناو</span>
    <span class="a-price"><span class="a-offscreen">2.63 SAR</span></span>
    <div>خصم 4.00 ريال</div><div>توصيل مجاني على الطلبات التي تزيد عن 30 ريال</div>
  </div>
</div>
<a class="s-pagination-next" href="/s?page=3">Next</a>
</body></html>"""


async def check():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("AMAZON_BROWSER_CHANNEL") or None)
        try:
            page = await browser.new_page()

            async def route(request):
                if request.request.url.endswith("page=3"):
                    await request.fulfill(status=503, body="Unavailable")
                elif request.request.url.endswith("page=2"):
                    await request.fulfill(status=200, content_type="text/html; charset=utf-8", body=RESULTS)
                else:
                    await request.fulfill(status=200, content_type="text/html", body="<html></html>")

            await page.route("https://www.amazon.sa/**", route)
            await page.goto("https://www.amazon.sa/")
            snapshot = await fetch_search_page(page, "https://www.amazon.sa/s?page=2")
            assert snapshot["next_href"] == "/s?page=3"
            assert snapshot["title"] == "Results"
            assert snapshot["count_text"] == "25-48 of 2000 results"
            product, = snapshot["cards"]
            assert product["asin"] == "B000000001"
            assert product["title"] == "Test product"
            assert product["image_url"].endswith("example.jpg")
            assert product["price_text"] == "2.50 SAR"
            assert product["reference_price_text"] == "3.95 SAR"
            assert "Prime Deal: Extra 20% off" in product["text"]
            assert "4.00" not in product["text"]
            assert product["amazon_now"][0]["price_text"] == "2.63 SAR"
            assert "4.00" in product["amazon_now"][0]["text"]
            for language in ("en", "ar"):
                localized = await fetch_search_page(page, f"https://www.amazon.sa/-/{language}/s?page=2")
                assert localized["cards"] == snapshot["cards"]
            failed = await fetch_search_page(page, "https://www.amazon.sa/s?page=3")
            assert failed["status"] == 503 and not failed["cards"]
            category_nodes = ("16966424031",)
            category_url = "https://www.amazon.sa/b?node=16966424031&page=2"
            category = await fetch_search_page(page, category_url, category_nodes=category_nodes)
            assert category["cards"] == snapshot["cards"]
            assert await fetch_search_page(page, category_url) is None
            assert await fetch_search_page(page, "https://www.amazon.sa/b/?node=123") is None
            assert await fetch_search_page(page, "https://www.amazon.sa/dp/B000000001") is None
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(check())
