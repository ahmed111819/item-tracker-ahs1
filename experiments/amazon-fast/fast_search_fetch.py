"""Fetch Amazon search documents from an existing Amazon browser page."""

import asyncio
import re
from urllib.parse import parse_qs, urlsplit


SEARCH_PATH = re.compile(r"/(?:-/(?:ar|en)/)?s/?")
CATEGORY_PATH = re.compile(r"/(?:-/(?:ar|en)/)?b/?")
CATEGORY_NODES = frozenset(("16966424031", "16966426031", "16966428031"))


_FETCH_SEARCH = r"""
async url => {
    const response = await fetch(url, {signal: AbortSignal.timeout(20000)});
    const result = {
        status: response.status, url: response.url, title: '', body: '',
        retry_after: response.headers.get('Retry-After'),
        network_headers: {
            'retry-after': response.headers.get('Retry-After'),
            'x-amz-cf-pop': response.headers.get('X-Amz-Cf-Pop'),
            'x-cache': response.headers.get('X-Cache'),
            'x-amzn-waf-action': response.headers.get('x-amzn-waf-action'),
        },
        waf_action: response.headers.get('x-amzn-waf-action') || '',
        count_text: '', cards: [], next_href: '', next_exists: false,
        next_disabled: false, next_state: 'unknown',
    };
    if (response.status !== 200) return result;

    // Template contents are inert. This reads the returned markup without
    // navigating or loading the scripts, images, and media in each result.
    const template = document.createElement('template');
    template.innerHTML = await response.text();
    const root = template.content;
    root.querySelectorAll('script, style, noscript, template').forEach(node => node.remove());
    const read = node => (node?.textContent || '').replace(/\s+/g, ' ').trim();
    result.title = read(root.querySelector('title'));
    result.count_text = read(root.querySelector('.s-result-count, [data-component-type="s-result-info-bar"]'));

    const next = root.querySelector('.s-pagination-next');
    if (next) {
        result.next_exists = true;
        result.next_disabled = next.classList.contains('s-pagination-disabled')
            || next.getAttribute('aria-disabled') === 'true' || next.disabled === true;
        result.next_href = next.getAttribute('href') || '';
        result.next_state = result.next_disabled ? 'disabled' : (result.next_href ? 'enabled' : 'unknown');
    }
    const cards = Array.from(root.querySelectorAll('[data-component-type="s-search-result"]'));
    result.cards = cards.map(card => {
        const diagnostic = card.getAttribute('data-asin') === 'B0CVQS9NK4' ? {
            raw_card: card.textContent,
            labels: Array.from(card.querySelectorAll('[aria-label], [title], [alt]'),
                n => n.getAttribute('aria-label') || n.getAttribute('title') || n.getAttribute('alt'))
                .filter(t => t && !t.includes('://')),
        } : {};
        const currentOffer = card.querySelector('[data-cy="price-recipe"]') || card;
        const otherOffers = Array.from(card.querySelectorAll('[data-cy="multi-offer-display"]'));
        const nowOffers = otherOffers.filter(offer => /أمازون ناو|Amazon Now/i.test(read(offer)));
        const extractPrices = offer => ({
            price_text: read(offer.querySelector(
                '.a-price:not([data-a-strike="true"]):not(.a-text-price) .a-offscreen')),
            reference_price_text: read(offer.querySelector(
                '[data-a-strike="true"] .a-offscreen, .a-text-price .a-offscreen')),
        });
        const amazonNow = nowOffers.map(offer => ({ ...extractPrices(offer), text: read(offer) }));
        // The normal scanner classifies the regular offer. An Amazon Now
        // price or shipping threshold must not leak into that classification.
        nowOffers.forEach(offer => offer.remove());
        // Detached templates have no innerText layout. Keep the visible
        // price's last digit separate from a following "3 for 2" badge.
        // Keep eligibility qualifiers and the offer in the same clause.
        card.querySelectorAll('.a-price, [data-cy="delivery-recipe"], .s-coupon-unclipped').forEach(node => {
            node.before(' ');
            node.after(' ');
        });
        // A title such as "up to 100 meters" is not a promotion condition.
        const heading = card.querySelector('h2');
        const title = card.querySelector('h2, [data-cy="title-recipe"], .a-size-base-plus, .a-size-medium');
        const titleText = read(title);
        if (heading && titleText.length > 8 && currentOffer !== card &&
                !currentOffer.contains(heading) && !heading.contains(currentOffer)) {
            heading.replaceWith(' ');
        }
        const image = card.querySelector('img.s-image') || card.querySelector('img');
        let imageUrl = image && ['data-old-hires', 'src', 'data-src']
            .map(attribute => image.getAttribute(attribute))
            .find(value => value && /^https?:\/\//i.test(value));
        if (!imageUrl && image) {
            try {
                imageUrl = Object.keys(JSON.parse(image.getAttribute('data-a-dynamic-image') || '{}'))
                    .find(value => /^https?:\/\//i.test(value));
            } catch (_) {}
        }
        return {
            ...diagnostic, asin: card.getAttribute('data-asin'), title: titleText, text: read(card),
            ...extractPrices(currentOffer), image_url: imageUrl || null, amazon_now: amazonNow,
            promotion_links: Array.from(card.querySelectorAll('a[href*="/promotion/psp/"]'), link => ({
                url: new URL(link.getAttribute('href'), response.url).href, label: read(link),
            })),
        };
    });
    if (!result.cards.some(card => card.asin)) result.body = read(root).slice(0, 5000);
    return result;
}
"""


def is_category_entry(url):
    target = urlsplit(url)
    query = parse_qs(target.query)
    nodes = query.get("node", [])
    return bool(
        target.scheme == "https" and target.hostname == "www.amazon.sa"
        and CATEGORY_PATH.fullmatch(target.path)
        and len(nodes) == 1 and nodes[0] in CATEGORY_NODES
        and query.get("page", ["1"]) == ["1"]
    )


def is_search_results_url(url):
    return SEARCH_PATH.fullmatch(urlsplit(url).path) is not None


class FastSearchSession:
    # Recover one interrupted evaluation after the existing tab navigates.

    def __init__(self, page):
        self.page = page
        self.lock = asyncio.Lock()
        self.generation = 0

    async def fetch(self, url):
        generation = self.generation
        try:
            return await _fetch_search_page(self.page, url)
        except Exception as error:
            message = str(error).lower()
            if not any(marker in message for marker in (
                "execution context was destroyed", "cannot find context with specified id",
            )):
                raise

        async with self.lock:
            if generation == self.generation:
                await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
                current = urlsplit(self.page.url)
                if (
                    current.scheme != "https" or current.hostname != "www.amazon.sa"
                    or current.path.lower().startswith(("/errors/validatecaptcha", "/ap/signin"))
                ):
                    raise RuntimeError("Amazon fetch tab navigated away from the search session.")
                title = (await asyncio.wait_for(self.page.title(), timeout=5)).lower()
                if any(marker in title for marker in ("robot check", "captcha", "نعتذر", "sorry", "access denied")):
                    raise RuntimeError("Amazon fetch tab is displaying an access error.")
                self.generation += 1
                print("Amazon fetch tab recovered after navigation.")

        return await _fetch_search_page(self.page, url)


async def fetch_search_page(page, url):
    if isinstance(page, FastSearchSession):
        return await page.fetch(url)
    return await _fetch_search_page(page, url)


async def _fetch_search_page(page, url):
    """Return a page snapshot, or None when the URL needs regular navigation."""
    target = urlsplit(url)
    origin = urlsplit(page.url)
    if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
        return None
    if target.scheme != "https" or target.hostname != "www.amazon.sa":
        return None
    if not is_search_results_url(url) and not is_category_entry(url):
        return None
    return await page.evaluate(_FETCH_SEARCH, url)
