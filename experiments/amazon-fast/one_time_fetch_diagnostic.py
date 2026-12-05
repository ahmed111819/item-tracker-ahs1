"""Single-stream Amazon search diagnostic. No database writes or notifications."""

import asyncio
import base64
import html
import json
from contextlib import suppress
from html.parser import HTMLParser
from pathlib import Path
from time import time
from urllib.parse import urlsplit

from playwright.async_api import async_playwright
from fast_search_fetch import fetch_search_page
from fast_search_probe import DEFAULT_URL, page_url
from search_page_batch import confirms_no_results
from search_retry_rounds import retry_deadline


OUT = Path("amazon-fetch-diagnostic")
HOME = "https://www.amazon.sa/"
MAX_PAGES = 200
ATTEMPTS = 4
RETRY_SECONDS = 5
RUN_SECONDS = 480
CHALLENGE = ("captcha", "robot check", "access denied", "automated access")
APOLOGY = ("نعتذر", "sorry")


class ResponseText(HTMLParser):
    ignored = {"script", "style", "template", "noscript"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.title = []
        self.in_title = False
        self.in_body = False
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.ignored:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag == "body":
            self.in_body = True

    def handle_endtag(self, tag):
        if tag in self.ignored:
            self.skip = max(self.skip - 1, 0)
        elif tag == "title":
            self.in_title = False
        elif tag == "body":
            self.in_body = False

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.title.append(data)
        elif self.in_body:
            self.parts.append(data)


def headers_for(response):
    return response.headers.get("retry-after") if response else None


def report(event, **fields):
    print("DIAG " + json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


def redact_body(text):
    return " ".join(text.split())[:500]


async def capture(context, name, row, response=None, cards=()):
    target = OUT / f"{name}.jpg"
    if target.exists():
        return
    tab = None
    try:
        # Read text from the original response and show it as evidence without
        # rendering executable or remote content from the returned HTML.
        response_text = ResponseText()
        if response:
            try:
                response_text.feed((await response.text())[:400000])
            except Exception:
                pass
        actual_title = redact_body(" ".join(response_text.title)) or row["title"]
        actual_body = redact_body(" ".join(response_text.parts)) or row.get("excerpt", "")
        if not cards:
            report("response_text", filename=target.name, status=row["status"], title=actual_title, excerpt=actual_body)
        if cards:
            entries = []
            for card in cards[:5]:
                title = html.escape(card.get("title") or "")
                price = html.escape(card.get("price_text") or "")
                entries.append(f"<li>{title} <small>{price}</small></li>")
            details = "<ul>" + "".join(entries) + "</ul>"
        else:
            details = (f"<h2>Response text</h2><p dir='auto'>{html.escape(actual_body or 'No response text available.')}</p>"
                       f"<p>Recorded outcome: {html.escape(row['reason'])}</p>")
        label = html.escape(f"Amazon.sa fast fetch | Page {row['page']} | Attempt {row['attempt']} | HTTP {row['status']}")
        extra = html.escape(
            f"{row['cards']} product cards | Title: {actual_title or '—'} | "
            f"Retry-After: {row['retry_after'] or 'not provided'}"
        )
        tab = await context.new_page()
        await tab.set_content(
            '<meta charset="utf-8"><style>body{font:18px system-ui;margin:26px;color:#172234}'
            'h1{font-size:26px} small{color:#37495d}li{margin:.75em 0}</style>'
            f"<h1>{label}</h1><p>{extra}</p>{details}",
            wait_until="domcontentloaded",
        )
        await tab.screenshot(path=str(target), type="jpeg", quality=68)
        # The artifact contains the original JPEG too. Small chunks provide a
        # way to deliver it when the caller cannot open the private artifact.
        encoded = base64.b64encode(target.read_bytes()).decode("ascii")
        print(f"::group::Screenshot {target.name}", flush=True)
        for offset in range(0, len(encoded), 1800):
            print(f"IMAGE {target.name} {encoded[offset:offset + 1800]}", flush=True)
        print("::endgroup::", flush=True)
    except Exception as error:
        report("screenshot_error", filename=target.name, reason=type(error).__name__)
    finally:
        if tab is not None:
            with suppress(Exception):
                await tab.close()


def is_challenge(result):
    return any(word in f"{result.get('title', '')} {result.get('body', '')}".lower() for word in CHALLENGE)


def is_accepted_response(response, url):
    if response.request.resource_type != "fetch" or 300 <= response.status <= 399:
        return False
    original = response.request
    while original.redirected_from:
        original = original.redirected_from
    return original.url == url


def context_report(number, attempt, result, reason):
    return dict(page=number, attempt=attempt, status=result.get("status"), title=result.get("title", ""),
                cards=sum(bool(card.get("asin")) for card in result.get("cards", [])),
                retry_after=result.get("retry_after"), reason=reason,
                excerpt=redact_body(result.get("body", "")))


async def pause_for_retry(header, deadline):
    now = time()
    wait = max(RETRY_SECONDS, retry_deadline(header, now) - now)
    if now + wait >= deadline:
        return False
    await asyncio.sleep(wait)
    return True


async def start_session(page, images, deadline):
    for attempt in range(1, ATTEMPTS + 1):
        response = None
        try:
            response = await page.goto(HOME, wait_until="domcontentloaded", timeout=16000)
            status = response.status if response else None
            title = await page.title()
            reason = "amazon-home"
            if status == 200 and not any(x in title.lower() for x in CHALLENGE + APOLOGY):
                report("home", status=status, title=title, attempt=attempt)
                return True
        except Exception as exc:
            status = response.status if response else None
            title = ""
            reason = type(exc).__name__
        row = context_report("home", attempt, {"status": status, "title": title,
                                              "retry_after": headers_for(response)}, reason)
        report("issue", **row)
        await capture(images, f"home-{status or 'network'}", row, response)
        if status in {403, 429} or any(x in title.lower() for x in CHALLENGE):
            return False
        if attempt == ATTEMPTS or not await pause_for_retry(row["retry_after"], deadline):
            return False
    return False


async def sample(page, url):
    async with page.expect_response(lambda response: is_accepted_response(response, url), timeout=22000) as observation:
        result = await fetch_search_page(page, url)
    return result or {}, await observation.value


async def scan(page, images, deadline):
    if not await start_session(page, images, deadline):
        return dict(pages=0, products=0, unique_products=0, reason="home_unavailable")
    pages = 0
    products = 0
    all_asins = set()
    signatures = set()
    reason = "configured_page_limit"
    for number in range(1, MAX_PAGES + 1):
        if time() >= deadline:
            reason = "time_budget"
            break
        url = page_url(DEFAULT_URL, number)
        accepted = False
        for attempt in range(1, ATTEMPTS + 1):
            response = None
            try:
                result, response = await sample(page, url)
                status = result.get("status")
                cards = [card for card in result.get("cards", []) if card.get("asin")]
                challenged = is_challenge(result)
                if status == 200 and not challenged and cards:
                    accepted = True
                    row = context_report(number, attempt, result, "products")
                    report("page", **row)
                    if number == 1:
                        await capture(images, "first-page", row, cards=cards)
                    break
                if status == 200 and not challenged and confirms_no_results(result.get("body", "")):
                    return dict(pages=pages, products=products, unique_products=len(all_asins), reason="confirmed_empty_end")
                reason = "challenge" if challenged else (f"http_{status}" if status and status != 200 else "no_product_cards")
            except Exception as error:
                status = None
                result = {}
                challenged = False
                reason = type(error).__name__
            row = context_report(number, attempt, result, reason)
            report("issue", **row)
            await capture(images, f"issue-{reason.lower()}", row, response)
            if status in {403, 429} or challenged or attempt == ATTEMPTS:
                break
            if not await pause_for_retry(row["retry_after"], deadline):
                reason = "retry_after_or_time_budget"
                break
        if not accepted:
            break
        signature = frozenset(card["asin"] for card in cards)
        if signature in signatures:
            reason = "repeated_result_page"
            row = context_report(number, attempt, result, reason)
            report("issue", **row)
            await capture(images, "repeated-result-page", row, cards=cards)
            break
        signatures.add(signature)
        all_asins.update(signature)
        pages += 1
        products += len(cards)
        if result.get("next_disabled"):
            reason = "confirmed_last_page"
            break
        reason = "configured_page_limit"
        await asyncio.sleep(0.8)
    return dict(pages=pages, products=products, unique_products=len(all_asins), reason=reason)


async def main():
    OUT.mkdir(exist_ok=True)
    deadline = time() + RUN_SECONDS
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")
        try:
            context = await browser.new_context(locale="en-US", timezone_id="Asia/Riyadh",
                                                viewport={"width": 1060, "height": 475})
            images = await browser.new_context(viewport={"width": 1060, "height": 475})
            await images.route("**/*", lambda route: route.abort())
            page = await context.new_page()
            result = await scan(page, images, deadline)
            report("summary", **result)
            (OUT / "summary.json").write_text(json.dumps(result, indent=2))
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
