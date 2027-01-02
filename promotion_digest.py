"""Collect distinct Amazon promotion pages and send one digest per scanner run."""

import html
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from deal_offer_rules import OTHER_SELLERS, PRICE_LABEL, classify_offers, number, offer_rate
from deal_parser_v2 import normalize_text

PROMOTION_PATH = re.compile(r"(/-/[a-z]{2})?/promotion/psp/([A-Z0-9]{8,24})/?", re.I)
FLAT_RATE = re.compile(
    r"(?:(?:buy\s*&\s*)?get\s+extra|save|خصم(?:\s+إضافي)?|وفر)\s+"
    r"(\d+(?:\.\d+)?)\s*%\s*(?:off)?\.?", re.I
)
CAPPED_RATE = re.compile(
    r"(?:save|get\s+extra)\s+(\d+(?:\.\d+)?)\s*%\s*(?:off\s+)?"
    r"up\s+to\s+SAR\s*(\d+(?:\.\d+)?)\.?", re.I
)
QUANTITY_FOR_PRICE = re.compile(
    r"(?:(?:get|buy)\s+(?:any\s+)?|(?:احصل\s+على|اشتر(?:ي)?)\s*)?"
    r"(\d+)\s*(?:(?:items?|قطع|قطعة)\s*)?"
    r"(?:for\s+(?:the\s+)?price\s+of|بسعر)\s*(\d+)\s*\.?",
    re.I,
)
MIN_RATE = Decimal(10)
CACHE_KEY = os.getenv("PROMOTION_DIGEST_CACHE_KEY", "promotion-digest")
CACHE_SECONDS = 3 * 60 * 60
PAGE_READ_SECONDS = 90
PROMOTION_RESULTS = "promotion-page-results"
PRODUCT_LOOKUP_LIMIT = 12
PRODUCT_LOOKUPS_PER_HINT = 2
PRODUCT_LOOKUP_SECONDS = 20
PRODUCT_MISS_SECONDS = 90 * 60
PRODUCT_MISSES_FILE = "product-link-misses.jsonl"
OFFER_HINT = re.compile(
    r"(?:save|get\s+extra|وفر|خصم(?:\s+يصل\s+إلى)?)\s*(?:\d+(?:\.\d+)?\s*%|%\s*\d+)"
    r"|(?:get\s+)?\d+(?:\.\d+)?\s*%\s*off\s+(?:on|at)\s+checkout\b"
    r"|(?:save|get|وفر|خصم)\s*(?:SAR|SR)?\s*\d+(?:\.\d+)?\s*(?:ريال|SAR|SR)?\s*(?:off\s+)?(?:on|when|على|عند)"
    r"|(?:buy|purchase|get|اشتر(?:ي)?|احصل\s+على)\s+(?:any\s+)?(?:\d+|one|two|three|قطعتين|منتجين|ثلاثة?)\b"
    r"|(?<![\d.,])\d+\s*(?:for\s+(?:the\s+price\s+of\s+)?|بسعر\s*|بثمن\s*)\d+(?![\d.])"
    r"|(?<![\d.,])\d+\s*(?:for|بسعر|مقابل)\s*(?:(?:SAR|SR)\s*\d+|\d+(?:\.\d+)?\s*(?:ريال|SAR|SR))"
    r"|(?<![\d.,])\d+\s*\+\s*\d+\s*(?:free|مجانا|مجانية)"
    r"|(?<![\d.,])\d+(?:\.\d+)?\s*%\s*off\s+(?:promotion available|SAR\s*[\d,.]+\s+purchase from this seller)",
    re.I,
)
PRODUCT_PROMOTION_LINKS = (
    'a[id="emphasisLink"][href*="/promotion/psp/"], '
    '#promotions_feature_div a[href*="/promotion/psp/"], '
    '[id^="promoMessage"] a[href*="/promotion/psp/"]'
)
PERCENTAGES = re.compile(r'(\d+(?:\.\d+)?)\s*%|%\s*(\d+(?:\.\d+)?)')


def only_low_rates(title):
    """Keep mixed tiers when at least one advertised rate exceeds the cutoff."""
    rates = PERCENTAGES.findall(title)
    return bool(rates) and all(number(a or b) < MIN_RATE for a, b in rates)


def low_basket_rate(offer):
    return (offer_rate(offer) < MIN_RATE
            or offer["stated_discount_percent"] < MIN_RATE)


@dataclass
class Promotion:
    url: str
    title: str = ""
    products: dict = field(default_factory=dict)
    complete: bool = False
    banner_read: bool = False


def promotion_link(url):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        match = PROMOTION_PATH.fullmatch(parsed.path)
        if parsed.scheme != "https" or parsed.netloc.lower() not in {"www.amazon.sa", "amazon.sa"} or not match:
            return None
    except ValueError:
        return None
    locale, code = match.groups()
    code = code.upper()
    return code, f"https://www.amazon.sa{(locale or '').lower()}/promotion/psp/{code}"


def promotion_hint(text):
    """Find a badge worth inspecting without inferring a campaign from the wording."""
    primary = OTHER_SELLERS.split(text or "", maxsplit=1)[0]
    for line in (primary if PRICE_LABEL.search(primary) else text or "").splitlines():
        label = clean_offer_title(line)
        # Fast cards flatten the badge between the price and delivery text.
        if PRICE_LABEL.search(label):
            tail = PRICE_LABEL.split(label, maxsplit=2)[1]
            tail = OTHER_SELLERS.split(tail, maxsplit=1)[0]
            tail = re.split(r'(?:free\s+)?delivery|add to cart|توصيل مجاني|إضافة إلى عربة', tail, flags=re.I)[0]
            badge = OFFER_HINT.search(tail)
            if badge:
                label = tail[badge.start():].strip()
        if len(label) <= 180 and OFFER_HINT.match(label) and not only_low_rates(label):
            return label.casefold()
    return ""


def record_promotion_links(bot_id, snapshots):
    folder = os.getenv("SCAN_REPORT_DIR")
    if not folder:
        return
    bot_id = bot_id.removeprefix("fast-test-")
    rows = []
    candidates = []
    asins = set()
    for card in snapshots:
        asin = card.get("asin") or ""
        if not re.fullmatch(r"[A-Z0-9]{10}", asin):
            continue
        asins.add(asin)
        title = str(card.get("title") or asin)[:300]
        price = card.get("price_text")
        has_link = False
        for item in card.get("promotion_links", []):
            url, label = (item.get("url"), item.get("label")) if isinstance(item, dict) else (item, None)
            link = promotion_link(url)
            if link:
                has_link = True
                label = clean_offer_title(label)
                confirmed_low = label if only_low_rates(label) else ""
                rows.append((link[1], asin, title, price, confirmed_low))
        if not has_link and (hint := promotion_hint(card.get("text"))):
            candidates.append((asin, title, price, hint))
    if asins:
        try:
            root = Path(folder)
            root.mkdir(parents=True, exist_ok=True)
            with (root / f"observed-{bot_id}.txt").open("a", encoding="ascii") as stream:
                stream.writelines(asin + "\n" for asin in sorted(asins))
            if rows:
                with (root / f"promotions-{bot_id}.jsonl").open("a", encoding="utf-8") as stream:
                    stream.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
            if candidates:
                with (root / f"promotion-candidates-{bot_id}.jsonl").open("a", encoding="utf-8") as stream:
                    stream.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in candidates)
        except OSError as error:
            print(f"Could not save promotion links ({type(error).__name__}).")


def json_rows(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def register(promotions, url):
    link = promotion_link(url)
    if link is None:
        return None
    code, canonical = link
    return promotions.setdefault(code, Promotion(canonical))


def load_discoveries(folder):
    from deal_parser_v2 import parse_price

    promotions = {}
    for path in sorted(folder.glob("promotions-bot*.jsonl")):
        for url, asin, title, price, *labels in json_rows(path):
            offer = register(promotions, url)
            if offer:
                if labels and labels[0] and not offer.title:
                    offer.title = labels[0]
                current = offer.products.get(asin)
                if current is None or current[1] is None:
                    offer.products[asin] = (title, parse_price(price))
    return promotions


def load_observed_asins(folder):
    return {
        asin
        for path in folder.glob("observed-bot*.txt")
        for asin in path.read_text(encoding="ascii").splitlines()
    }


def refresh_discoveries(discoveries, cache, now, results=None):
    """Reuse verified campaign membership until its cache expires."""
    recent = {
        code: saved for code, saved in cache.items()
        if now - saved["checked_at"] < CACHE_SECONDS
        and (saved.get("banner_read") or not BANNER_MAX.fullmatch(clean_offer_title(saved["title"])))
    }
    for code, offer in discoveries.items():
        if code in recent:
            saved = recent[code]
            offer.title = offer.title or saved["title"]
            offer.banner_read = bool(saved.get("banner_read"))
            for asin, product in saved["products"].items():
                if asin not in offer.products or offer.products[asin][1] is None:
                    offer.products[asin] = product
            offer.complete = True
    complete_discoveries(discoveries, results)
    for code, offer in discoveries.items():
        if offer.complete:
            recent[code] = {
                "checked_at": recent.get(code, {}).get("checked_at", now),
                "url": offer.url,
                "title": offer.title,
                "banner_read": offer.banner_read,
                "products": offer.products,
            }
    return recent


def include_tracked_pages(promotions):
    password = os.getenv("GREEN_DEALS_DB_PASSWORD")
    if not password:
        return
    import psycopg

    try:
        with psycopg.connect(host="127.0.0.1", port=5432, dbname="green_deals_storage",
                             user="green_deals_bot", password=password, connect_timeout=8,
                             options="-c statement_timeout=15000") as conn:
            rows = conn.execute("""
                SELECT p.url, COALESCE(NULLIF(to_jsonb(p)->>'offer_terms', ''), p.title),
                       product.asin, product.title, product.price,
                       p.scan_started_at IS NULL AND p.last_error IS NULL
                           AND p.last_checked_at >= now() - interval '3 hours'
                FROM green_deal_pages AS p
                LEFT JOIN green_deal_products AS product
                  ON product.page_id = p.id AND product.present
                 AND product.last_seen_at >= now() - interval '3 hours'
                WHERE p.active AND (p.expires_on IS NULL OR
                    p.expires_on >= (now() AT TIME ZONE 'Asia/Riyadh')::date)
            """).fetchall()
    except psycopg.Error as error:
        print(f"Could not read tracked promotion pages ({type(error).__name__}).")
        return
    for url, title, asin, product_title, price, completed in rows:
        offer = register(promotions, url)
        if offer:
            if title and not offer.title:
                offer.title = title
            if asin:
                if asin not in offer.products or offer.products[asin][1] is None:
                    offer.products[asin] = (product_title, price)
                offer.complete |= bool(completed)


def promotion_read_error(error):
    message = str(error)
    status = re.search(r"\bHTTP (\d{3})\b", message)
    if type(error).__name__ == "PromotionPageUnavailable":
        return f"HTTP {status[1]}" if status else "Amazon returned no usable promotion listing"
    if message.startswith(("Could not load next batch", "Show more label")):
        return "Show More did not load the next batch"
    if message.startswith("Pagination limit reached"):
        return "promotion pagination limit reached"
    return type(error).__name__


SELLER_PURCHASE = re.compile(
    r'(\d+(?:\.\d+)?)\s*%\s*off\s+SAR\s*([\d,]+(?:\.\d+)?)\s+purchase from this seller\.?', re.I
)
BANNER_MAX = re.compile(r'(?:up to|خصم يصل إلى|خصم حتى)\s*(\d+(?:\.\d+)?)\s*%\s*'
                        r'(?:off if you qualify|إذا كنت مؤهلا)?\.?', re.I)
BANNER_TIER = re.compile(r'(?:خصم\s*)?(\d+(?:\.\d+)?)\s*%\s*(?:off any|على أي|عند شراء)\s*'
                         r'(\d+)(?:\s*(?:قطع|منتجات))?', re.I)


def banner_terms(heading, claim):
    """Only expand a conditional maximum if the entire tier schedule is explicit."""
    heading = clean_offer_title(heading)
    ceiling = BANNER_MAX.fullmatch(heading)
    if not ceiling:
        return heading
    tiers = []
    for part in re.split(r'[,،;؛]', normalize_text(claim)):
        match = BANNER_TIER.fullmatch(part.strip().rstrip('.'))
        if not match:
            return heading
        rate, qty = number(match[1]), int(match[2])
        if not 0 < rate <= 100 or not 1 <= qty <= 1000:
            return heading
        if tiers and (qty <= tiers[-1][0] or rate <= tiers[-1][1]):
            return heading
        tiers.append((qty, rate))
    if len(tiers) < 2 or tiers[-1][1] != number(ceiling[1]):
        return heading
    return ", ".join(f"Buy {qty} Get {rate}%" for qty, rate in tiers)


def read_campaign_header(page):
    heading, claim, body = page.evaluate("""() => {
        const visible = selector => [...document.querySelectorAll(selector)]
            .find(el => el.getClientRects().length && !el.closest('[data-asin]'))?.innerText?.trim() || '';
        return [visible('#promotionTitle h1') || visible('#promotionTitle') || visible('h1'),
                visible('.promotionHowToClaimMessage'), document.body?.innerText || ''];
    }""")
    return banner_terms(heading, claim), body


def scan_page(url, output):
    from green_promotion_tracker import collect_products, parse_expiry_date
    from datetime import datetime
    from zoneinfo import ZoneInfo

    with output.open("w", encoding="utf-8") as stream:
        def write(row):
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()

        def remember_title(heading, body, title):
            document_title = clean_offer_title(title)
            expiry = parse_expiry_date(body)
            today = datetime.now(ZoneInfo("Asia/Riyadh")).date()
            offer_title = clean_offer_title(heading) or document_title
            if offer_title.lower() in {"amazon.sa", "amazon", "robot check", "sorry!"}:
                offer_title = ""
            ended = re.search(r'(?im)^\s*(?:promotion has ended|this promotion has ended|انتهى (?:هذا )?العرض)\b', body)
            write({"title": offer_title, "expired": bool(ended or (expiry and expiry < today))})

        def remember_products(products):
            write({"products": {asin: [item[0], float(item[1])] for asin, item in products.items()}})

        try:
            collect_products(url, remember_products, remember_title,
                             browser_channel=os.getenv("AMAZON_BROWSER_CHANNEL") or None,
                             read_header=read_campaign_header)
        except Exception as error:
            write({"error": promotion_read_error(error)})
        else:
            write({"complete": True})


def read_promotion_page(code, url, output, timeout):
    try:
        result = subprocess.run(
            [sys.executable, __file__, "--read-page", url, str(output)],
            check=False, timeout=timeout, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        print(f"Time limit reached while reading promotion {code}.")
        return
    if result.returncode or not output.exists():
        print(f"Promotion {code} reader returned no result (exit {result.returncode}).")
        return
    for row in json_rows(output):
        if reason := row.get("error"):
            print(f"Promotion {code} scan incomplete: {reason}.")


def apply_promotion_page(offer, output):
    """Apply any available batches and return whether the page has expired."""
    if not output.exists():
        return False
    for row in json_rows(output):
        if row.get("expired"):
            return True
        if row.get("title"):
            offer.title = row["title"]
            offer.banner_read = True
        offer.products.update(row.get("products", {}))
        offer.complete |= row.get("complete", False)
    return False


def load_promotion_cache():
    from psycopg import Error as StorageError
    from postgres_storage import load_state

    try:
        return load_state(CACHE_KEY, allow_missing=True)
    except (StorageError, RuntimeError) as error:
        print(f"Could not load promotion cache ({type(error).__name__}).")
        return None


class ProductLookupUnavailable(RuntimeError):
    """A product lookup did not reach a valid product page."""


def scan_product_links(asin):
    """Read links attached to promotions on this ASIN's own product page."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright

    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        raise ProductLookupUnavailable("invalid ASIN")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True,
                                             channel=os.getenv("AMAZON_BROWSER_CHANNEL") or None)
        try:
            page = browser.new_page(locale="en-US", timezone_id="Asia/Riyadh")
            try:
                response = page.goto(f"https://www.amazon.sa/-/en/dp/{asin}",
                                     wait_until="domcontentloaded", timeout=12000)
            except PlaywrightTimeout:
                raise ProductLookupUnavailable("product page load timed out") from None
            if response is None:
                raise ProductLookupUnavailable("Amazon returned no HTTP response")
            if not response.ok:
                raise ProductLookupUnavailable(f"HTTP {response.status}")
            address = urlsplit(page.url)
            if (address.hostname not in {"www.amazon.sa", "amazon.sa"}
                    or not re.search(rf"/dp/{asin}(?:/|$)", address.path)):
                raise ProductLookupUnavailable("Amazon redirected away from the expected product")
            try:
                page.locator("#productTitle").wait_for(state="attached", timeout=3000)
            except PlaywrightTimeout:
                raise ProductLookupUnavailable("product details did not load") from None
            links = page.locator(PRODUCT_PROMOTION_LINKS)
            try:
                links.first.wait_for(state="attached", timeout=3000)
            except PlaywrightTimeout:
                return []
            return links.evaluate_all(
                "links => links.map(link => ({url: link.href, label: link.innerText}))"
            )
        finally:
            browser.close()


def read_product_links(asin):
    try:
        result = subprocess.run(
            [sys.executable, __file__, "--read-product-links", asin],
            capture_output=True, text=True, encoding="utf-8",
            timeout=PRODUCT_LOOKUP_SECONDS, check=True,
        )
        payload = json.loads(result.stdout)
        if isinstance(payload, list):
            return payload
        reason = payload.get("error", "unexpected reader output") if isinstance(payload, dict) else "unexpected reader output"
        print(f"Product promotion lookup incomplete for {asin}: {reason}.")
        return None
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as error:
        print(f"Product promotion lookup incomplete for {asin} ({type(error).__name__}).")
        return None


def recent_product_misses(misses, now):
    return {key: checked_at for key, checked_at in misses.items()
            if 0 <= now - checked_at < PRODUCT_MISS_SECONDS}


def merge_product_misses(results, previous, now):
    path = results / PRODUCT_MISSES_FILE
    updated = dict(previous)
    if path.exists():
        for key, checked_at in json_rows(path):
            updated[key] = max(checked_at, updated.get(key, 0))
    return recent_product_misses(updated, now)


def next_product_candidate(folder, known_asins, attempted, hint_counts, misses):
    recent_misses = recent_product_misses(misses, time.time())
    for path in sorted(folder.glob("promotion-candidates-bot*.jsonl")):
        for asin, title, price, hint in json_rows(path):
            if (asin not in known_asins and asin not in attempted
                    and hint_counts[hint] < PRODUCT_LOOKUPS_PER_HINT
                    and f"{asin}|{hint}" not in recent_misses):
                return asin, title, price, hint
    return None


def watch_discoveries(folder):
    """Read campaign links and a bounded sample of product pages alongside scanning."""
    results = folder / PROMOTION_RESULTS
    results.mkdir(parents=True, exist_ok=True)
    state = load_promotion_cache() or {}
    cache = state.get("promotions", {})
    misses = state.get("product_link_misses", {})
    attempted = set()
    attempted_products = set()
    hint_counts = defaultdict(int)
    product_discoveries = set()
    phase_directory = os.getenv("FAST_SCAN_PHASE_DIR")
    service_pause = Path(phase_directory) / "service-paused" if phase_directory else None

    def stopped():
        return (results / "stop").exists() or (service_pause is not None and service_pause.exists())

    while not stopped():
        discoveries = load_discoveries(folder)
        for code, offer in discoveries.items():
            if stopped():
                return
            saved = cache.get(code)
            if (code in attempted or (saved and time.time() - saved["checked_at"] < CACHE_SECONDS)
                    or only_low_rates(clean_offer_title(offer.title))):
                continue
            attempted.add(code)
            print(f"Reading discovered promotion during scanner run: {code}")
            read_promotion_page(code, offer.url, results / f"{code}.jsonl", PAGE_READ_SECONDS)
        if len(attempted_products) < PRODUCT_LOOKUP_LIMIT and not stopped():
            known_asins = {
                asin for offer in discoveries.values() for asin in offer.products
            } | product_discoveries
            for saved in cache.values():
                if time.time() - saved["checked_at"] < CACHE_SECONDS:
                    known_asins.update(saved["products"])
            candidate = next_product_candidate(folder, known_asins, attempted_products, hint_counts, misses)
            if candidate is not None:
                if stopped():
                    return
                asin, title, price, hint = candidate
                attempted_products.add(asin)
                hint_counts[hint] += 1
                found = read_product_links(asin)
                if found is None:
                    print(f"Product promotion lookup {len(attempted_products)}/{PRODUCT_LOOKUP_LIMIT}: "
                          f"{asin}, page unavailable.")
                    continue
                links = [link for link in found if promotion_link(link.get("url"))]
                print(f"Product promotion lookup {len(attempted_products)}/{PRODUCT_LOOKUP_LIMIT}: "
                      f"{asin}, {len(links)} link(s).")
                if not found:
                    with (results / PRODUCT_MISSES_FILE).open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps((f"{asin}|{hint}", time.time())) + "\n")
                if links:
                    product_discoveries.add(asin)
                    record_promotion_links("bot-details", [{
                        "asin": asin, "title": title, "price_text": price, "promotion_links": links,
                    }])
                continue
        time.sleep(2)


def complete_discoveries(promotions, results=None):
    deadline = time.monotonic() + 240

    def fetch(entry):
        code, offer = entry
        if offer.complete or only_low_rates(clean_offer_title(offer.title)):
            return None
        prefetched = results / f"{code}.jsonl" if results is not None else None
        if prefetched is not None and prefetched.exists():
            return code if apply_promotion_page(offer, prefetched) else None
        remaining = deadline - time.monotonic()
        if remaining < 3:
            return None
        with TemporaryDirectory() as directory:
            output = Path(directory) / "page.jsonl"
            read_promotion_page(code, offer.url, output, min(PAGE_READ_SECONDS, remaining))
            return code if apply_promotion_page(offer, output) else None

    with ThreadPoolExecutor(max_workers=2) as pool:
        expired = list(pool.map(fetch, promotions.items()))
    for code in expired:
        if code:
            promotions.pop(code, None)


def clean_offer_title(title):
    return re.sub(r"^Amazon\.sa\s*[:|–-]\s*|\s+(?:promotion|العرض)\s*$",
                  "", normalize_text(title), flags=re.I).strip()


def saving_for(title, price):
    """Return an effective basket percentage and whether it applies without a basket condition."""
    title = clean_offer_title(title)
    flat = FLAT_RATE.fullmatch(title)
    if flat:
        rate = number(flat[1])
        if rate and rate <= 100:
            return rate, True
    quantity = QUANTITY_FOR_PRICE.fullmatch(title)
    if quantity:
        total, paid = map(Decimal, quantity.groups())
        if 0 < paid < total <= 1000:
            return (total - paid) / total * 100, False
    unit_price = number(price)
    if not unit_price:
        return None
    capped = CAPPED_RATE.fullmatch(title)
    if capped:
        rate, cap = map(number, capped.groups())
        if rate and rate <= 100 and cap:
            return min(rate, cap / unit_price * 100), False
    deals = classify_offers(unit_price, None, title)
    options = [offer for offer in deals["offers"] if "coupon" not in offer["type"]
               and offer["type"] != "prime_price_promotion"]
    if not options or deals["unrecognized"]:
        return None
    rate = max(number(offer_rate(offer)) for offer in options)
    return rate, False


def campaign_quantity_alerts(promotions, observed_asins):
    """One group per verified campaign with eligible basket savings."""
    from fast_product_alerts import ProductAlert

    for code, campaign in promotions.items():
        link = promotion_link(campaign.url)
        if not link or link[0] != code or not campaign.complete or not observed_asins.intersection(campaign.products):
            continue
        wording = clean_offer_title(campaign.title)
        notices = {}
        for asin, (title, price) in campaign.products.items():
            if not number(price) or not re.fullmatch(r"[A-Z0-9]{10}", asin):
                continue
            deals = classify_offers(price, None, wording, estimate_campaign_basket=True)
            if deals["unrecognized"]:
                continue
            for offer in deals["offers"]:
                if not offer["quantity_condition"] or low_basket_rate(offer):
                    continue
                previous = notices.get(asin)
                if previous is None or offer_rate(offer) > offer_rate(previous.offer):
                    notices[asin] = ProductAlert(asin, "campaign", code, title, float(price), offer, None)
        if notices:
            yield code, notices


def caption_label(value, limit):
    # Telegram counts UTF-16 code units after HTML parsing.
    return html.escape(" ".join(value.split()).encode("utf-16-le")[:limit * 2].decode("utf-16-le", "ignore"))


def campaign_notice_text(campaign, notices):
    ranked = sorted(notices, key=lambda item: (-offer_rate(item.offer), item.asin))
    lines = [f'🎁 <a href="{campaign.url}">{caption_label(campaign.title, 95)}</a>',
             "الإجمالي التقديري لقطع متساوية السعر"]
    for item in ranked[:10]:
        offer = item.offer
        title = caption_label(item.title or item.asin, 34)
        lines.append(f'<a href="https://www.amazon.sa/dp/{item.asin}">{title}</a>\n'
                     f'{offer["quantity"]} قطع بـ {offer["pay_price"]:.2f} ريال · توفير {offer["discount_percent"]:.2f}%')
    if len(ranked) > 10:
        lines.append(f'<a href="{campaign.url}">شيّك البانر للباقي</a> ({len(ranked) - 10} منتج)')
    return "\n\n".join(lines)


def campaign_photo(url):
    """Capture the public offer heading and first products, never a challenge or redirect."""
    from playwright.sync_api import sync_playwright
    from green_promotion_tracker import wait_for_amazon_slot

    link = promotion_link(url)
    if not link:
        return None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, channel=os.getenv("AMAZON_BROWSER_CHANNEL") or None)
        try:
            page = browser.new_page(locale="en-US", timezone_id="Asia/Riyadh",
                                    viewport={"width": 1280, "height": 1050})
            wait_for_amazon_slot()
            response = page.goto(link[1], wait_until="domcontentloaded", timeout=18000)
            if not response or not response.ok:
                return None
            card = page.locator('[data-asin]:not([data-asin=""]) .a-price').first
            card.wait_for(state="visible", timeout=6000)
            actual = promotion_link(page.url)
            if not actual or actual[0] != link[0]:
                return None
            promotion_id = page.locator("#queryModel_promotionId")
            if promotion_id.count() and promotion_id.first.get_attribute("value") != link[0]:
                return None
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(800)
            jpeg = page.screenshot(type="jpeg", quality=80, timeout=5000)
            return jpeg
        finally:
            browser.close()


def queue_campaign_quantities(promotions, observed_asins):
    from fast_telegram_queue import enqueue
    from postgres_storage import _connect

    grouped = set()
    for code, notices in campaign_quantity_alerts(promotions, observed_asins):
        grouped.add(code)
        key = f"digest|quantity|{code}"
        with _connect() as connection:
            blocked = connection.execute(
                "SELECT asin FROM public.product_blocks WHERE asin = ANY(%s)", (list(notices),)
            ).fetchall()
        for row in blocked:
            notices.pop(row["asin"], None)
        if not notices:
            continue
        campaign = promotions[code]
        message = campaign_notice_text(campaign, notices.values())
        priority = max(item.offer["discount_percent"] for item in notices.values())
        queued = enqueue(key, priority=priority, text=message)
        print(f"Quantity campaign {code}: {len(notices)} products, queued={queued}.")
    return grouped


def overlap_blocks(promotions, diagnostics=None, observed_asins=None, *, identities=None):
    by_asin = defaultdict(list)
    for offer in promotions.values():
        for asin, (title, price) in offer.products.items():
            if observed_asins is None or asin in observed_asins:
                by_asin[asin].append((offer, title, price))
    blocks = []
    observed = below_threshold = unreadable = 0
    for asin, appearances in sorted(by_asin.items()):
        if len(appearances) < 2:
            continue
        observed += 1
        offers = []
        unknown = 0
        for offer, title, price in appearances:
            saving = saving_for(offer.title, price)
            if saving is None:
                unknown += 1
            elif saving[0] >= MIN_RATE:
                offers.append((offer, title, number(price), *saving))
        if len(offers) < 2:
            if len(offers) + unknown >= 2:
                unreadable += 1
            else:
                below_threshold += 1
            continue
        title = html.escape(" ".join(offers[0][1].split())[:120] or asin)
        lines = [f'<b><a href="https://www.amazon.sa/dp/{asin}">{title}</a></b>']
        for offer, _, _, rate, _ in offers:
            lines.append(f"• {offer_anchor(offer)} · {rate:.2f}٪ على إجمالي العرض")
        prices = {entry[2] for entry in offers}
        if len(prices) == 1 and None not in prices and all(entry[4] for entry in offers):
            remaining = Decimal(1)
            for entry in offers:
                remaining *= 1 - entry[3] / 100
            estimate = (1 - remaining) * 100
            lines.append(f"💰 توفير تقديري إذا قبلت أمازون الدمج: {estimate:.2f}٪")
        block = "\n".join(lines)
        blocks.append(block)
        if identities is not None:
            # Keep individual campaign identities stable when the list changes.
            for offer, _, _, rate, _ in offers:
                code = promotion_link(offer.url)[0]
                terms = clean_offer_title(offer.title).casefold()
                signature = hashlib.sha256(f"{code}|{terms}|{rate.normalize()}".encode()).hexdigest()
                identities[f"{asin}|{signature}"] = block
    if diagnostics is not None:
        diagnostics.update(observed=observed, below_threshold=below_threshold, unreadable=unreadable)
    return blocks


def queue_overlaps(promotions, observed_asins):
    from fast_telegram_queue import enqueue_page_digest
    from postgres_storage import _connect

    identities = {}
    overlap_blocks(promotions, observed_asins=observed_asins, identities=identities)
    if not identities:
        return
    asins = {key.split("|", 1)[0] for key in identities}
    with _connect() as connection:
        blocked = {row["asin"] for row in connection.execute(
            "SELECT asin FROM public.product_blocks WHERE asin = ANY(%s)", (list(asins),)
        ).fetchall()}
    eligible = {key for key in identities if key.split("|", 1)[0] not in blocked}

    def render(keys):
        blocks = list(dict.fromkeys(identities[key] for key in sorted(keys)))
        return [message_prefix() + message for message in paginate(
            "🎁 عروض المنتجات", ["الجمع حسب شروط أمازون."] + blocks)]

    def attach(connection, claimed):
        # A search card with a campaign link waits for the final page read.
        # Append the conditions while the sender is still waiting for scan_done.
        from fast_telegram_queue import PREFIX, waiting_for_promotions

        remaining = set(claimed)
        for asin in sorted({key.split("|", 1)[0] for key in claimed}):
            rows = connection.execute(
                """SELECT alert_key, details FROM public.alert_registry
                   WHERE alert_key LIKE %s AND status = 'reserved'
                     AND details->>'delivery' = 'pending'
                   ORDER BY reserved_at FOR UPDATE""",
                (PREFIX + asin + "|%",),
            ).fetchall()
            row = next((r for r in rows if waiting_for_promotions(r["details"])), None)
            if row is None:
                continue
            keys = {key for key in claimed if key.startswith(asin + "|")}
            block = identities[min(keys)].split("\n", 1)[1]
            details = row["details"]
            text = details["text"] + "\n\n🎁 عروض إضافية\n" + block
            if len(text.encode("utf-16-le")) > 2000:
                continue
            connection.execute(
                "UPDATE public.alert_registry SET details = details || %s::jsonb WHERE alert_key = %s",
                (json.dumps({"text": text}, ensure_ascii=False), row["alert_key"]),
            )
            remaining.difference_update(keys)
        return remaining

    claimed = enqueue_page_digest(eligible, render, category="overlap", attach=attach)
    print(f"Overlapping product offers: {len(eligible)} eligible, {len(claimed)} new.")


def offer_anchor(offer):
    label = html.escape(" ".join(offer.title.split())[:160] or offer.url.rsplit("/", 1)[-1])
    return f'<a href="{offer.url}">{label}</a>'


def paginate(title, blocks):
    pages = []
    page = ""
    for block in blocks:
        for part in block.splitlines():
            candidate = f"{page}\n{part}" if page else part
            if len(candidate) > 3300:
                pages.append(page)
                page = part
            else:
                page = candidate
        page += "\n"
    if page.strip():
        pages.append(page)
    return [f"<b>{title} · {index}/{len(pages)}</b>\n\n{page.rstrip()}" for index, page in enumerate(pages, 1)]


def build_messages(promotions, run_number, partial_run=False, *,
                   discovered_codes=None, observed_asins=None):
    discoveries = [
        offer for code, offer in promotions.items()
        if (discovered_codes is None or code in discovered_codes)
        and not only_low_rates(clean_offer_title(offer.title))
    ]
    coverage = sum(not offer.complete for offer in discoveries)
    run_label = f" · التشغيل {html.escape(run_number)}" if run_number else ""
    notes = [f"تعذر استكمال قراءة منتجات {coverage} من صفحات العروض."] if coverage else []
    if partial_run:
        notes.append("هذا الملخص مبني على الجزء الذي اكتمل من الفحص.")
    offers = [f"{index}. {offer_anchor(offer)}" for index, offer in enumerate(discoveries, 1)]
    messages = paginate(f"📋 صفحات العروض ({len(offers)}){run_label}", notes + offers) if offers else []
    diagnostics = {}
    overlaps = overlap_blocks(promotions, diagnostics, observed_asins)
    if overlaps:
        messages.extend(paginate(f"🎁 منتجات عليها أكثر من عرض ({len(overlaps)}){run_label}",
                                 notes + ["الدمج مرهون بشروط أمازون."] + overlaps))
    print(f"Promotion digest: {len(promotions)} pages, {coverage} incomplete, "
          f"{sum(len(offer.products) for offer in promotions.values())} product-page matches, "
          f"{len(overlaps)} eligible overlapping products.")
    if discovered_codes is not None:
        print(f"Promotion links: {len(discovered_codes)} discovered, {len(offers)} listed, "
              f"{len(promotions.keys() - discovered_codes)} from background sources only.")
    print(f"Promotion overlap details: {diagnostics['observed']} before filtering, "
          f"{diagnostics['below_threshold']} below threshold, {diagnostics['unreadable']} unreadable terms.")
    return messages


def queue_new_pages(promotions, discovered_codes, run_number, partial_run):
    """List a failed page once without advertising unverified terms."""
    from fast_telegram_queue import enqueue_page_digest

    candidates = set()
    labels = {}
    for code in discovered_codes:
        offer = promotions[code]
        title = clean_offer_title(offer.title)
        link = promotion_link(offer.url)
        if not link or link[0] != code:
            continue
        if only_low_rates(title):
            continue
        prices = {number(p) for _, p in offer.products.values()} - {None, 0}
        price = max(prices, default=None)
        parsed = classify_offers(price, None, title, estimate_campaign_basket=True)
        if parsed["offers"] and all(low_basket_rate(item) for item in parsed["offers"]):
            # A fixed saving can exceed the cutoff on a cheaper eligible item.
            if not any(not low_basket_rate(item) for p in prices - {price}
                       for item in classify_offers(p, None, title, estimate_campaign_basket=True)["offers"]):
                continue
        if CAPPED_RATE.fullmatch(title) and prices:
            best = saving_for(title, min(prices))
            if best and best[0] < MIN_RATE:
                continue
        # Reading the banner, computing a basket and finishing pagination
        # are independent. Never substitute a product-card guess for a banner.
        if not title or not (offer.complete or offer.banner_read):
            labels[code] = "رابط العرض · تعذر قراءة التفاصيل"
        elif seller := SELLER_PURCHASE.fullmatch(title):
            labels[code] = f"خصم {seller[1]}% على مشتريات بقيمة {seller[2]} ريال من هذا البائع"
        elif offer.complete and not parsed["unrecognized"] and any(
                item["quantity_condition"] for item in parsed["offers"]):
            continue
        elif parsed["unrecognized"] and not FLAT_RATE.fullmatch(title):
            labels[code] = f"{title} · حسب شروط العرض"
        candidates.add(code)

    def render(codes):
        pages = {}
        for code in sorted(codes):
            offer = promotions[code]
            pages[code] = Promotion(offer.url, labels.get(code, offer.title), offer.products,
                                    complete=offer.complete, banner_read=offer.banner_read)
        messages = build_messages(pages, run_number, partial_run, observed_asins=set())
        return [message_prefix() + message for message in messages]

    queued = enqueue_page_digest(candidates, render)
    print(f"Promotion list: {len(candidates)} eligible, {len(queued)} new, "
          f"{len(discovered_codes) - len(candidates)} deferred or excluded.")
    for code in sorted(queued):
        offer = promotions[code]
        print(f"Grouped promotion page queued: {code}.")
        print(f"Promotion {code}: title={clean_offer_title(offer.title)[:160]!r}, "
              f"banner={offer.banner_read}, products_complete={offer.complete}.")
    return queued


def message_prefix():
    label = os.getenv("TELEGRAM_MESSAGE_PREFIX", "").strip()
    return f"<b>{html.escape(label)}</b>\n\n" if label else ""


def send_messages(messages):
    prefix = message_prefix()
    if os.getenv("FAST_TELEGRAM_QUEUE") == "true":
        from fast_telegram_queue import enqueue_digest

        enqueue_digest([prefix + message for message in messages])
        return

    import requests

    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    thread = os.getenv("TELEGRAM_MESSAGE_THREAD_ID")
    with requests.Session() as session:
        for message in messages:
            payload = dict(chat_id=chat, text=prefix + message, parse_mode="HTML",
                           link_preview_options={"is_disabled": True})
            if thread:
                payload["message_thread_id"] = int(thread)
            for attempt in range(3):
                try:
                    response = session.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                            json=payload, timeout=15)
                except requests.RequestException as error:
                    raise RuntimeError("Telegram digest request failed.") from None
                if response.status_code == 429 and attempt < 2:
                    delay = response.json().get("parameters", {}).get("retry_after", 1)
                    time.sleep(min(int(delay), 30))
                    continue
                if response.ok and response.json().get("ok"):
                    break
                raise RuntimeError(f"Telegram digest failed (HTTP {response.status_code}).")


if __name__ == "__main__":
    if sys.argv[1] == "--read-page":
        scan_page(sys.argv[2], Path(sys.argv[3]))
    elif sys.argv[1] == "--read-product-links":
        try:
            payload = scan_product_links(sys.argv[2])
        except ProductLookupUnavailable as error:
            payload = {"error": str(error)}
        except Exception as error:
            payload = {"error": type(error).__name__}
        print(json.dumps(payload))
    elif sys.argv[1] == "--watch":
        watch_discoveries(Path(sys.argv[2]))
    else:
        from psycopg import Error as StorageError
        from postgres_storage import save_state

        folder = Path(sys.argv[1])
        offers = load_discoveries(folder)
        observed_asins = load_observed_asins(folder)
        previous = load_promotion_cache()
        state = previous or {}
        now = time.time()
        results = folder / PROMOTION_RESULTS
        recent = refresh_discoveries(offers, state.get("promotions", {}), now, results)
        misses = merge_product_misses(results, state.get("product_link_misses", {}), now)
        if previous is not None and (recent != state.get("promotions", {})
                                     or misses != state.get("product_link_misses", {})):
            try:
                save_state(CACHE_KEY, {"promotions": recent, "product_link_misses": misses})
            except StorageError as error:
                print(f"Could not save promotion cache ({type(error).__name__}).")
        discovered_codes = set(offers)
        for code, saved in recent.items():
            if code not in offers and observed_asins.intersection(saved["products"]):
                offers[code] = Promotion(saved["url"], saved["title"], saved["products"], complete=True)
        include_tracked_pages(offers)
        if os.getenv("FAST_TELEGRAM_QUEUE") == "true":
            grouped = queue_campaign_quantities(offers, observed_asins)
            offers = {code: item for code, item in offers.items() if code not in grouped}
            discovered_codes -= grouped
            queue_new_pages(offers, discovered_codes, os.getenv("GITHUB_RUN_NUMBER", ""),
                            os.getenv("SCAN_OUTCOME") != "success")
            # Only independently qualifying overlap alerts remain.
            offers = {code: item for code, item in offers.items() if item.complete}
            queue_overlaps(offers, observed_asins)
            sys.exit(0)
        messages = build_messages(
            offers, os.getenv("GITHUB_RUN_NUMBER", ""),
            os.getenv("SCAN_OUTCOME") != "success",
            discovered_codes=discovered_codes, observed_asins=observed_asins,
        )
        if messages:
            send_messages(messages)
