"""Buffer qualifying alerts away from the page processing workers."""

from __future__ import annotations

import asyncio
import html
from dataclasses import dataclass
from time import monotonic

from deal_offer_rules import offer_rate, select_qualifying_offer
from fast_telegram_queue import PREFIX

FAST_PROMOTION_THRESHOLD = 30.0


@dataclass(frozen=True)
class ProductAlert:
    asin: str
    kind: str
    signature: str
    title: str
    price: float
    offer: dict
    image_url: str | None
    source: dict | None = None
    visible: tuple = ()
    related: tuple = ()

    @property
    def key(self):
        return f"{self.asin}|{self.kind}|{self.signature}"


def select_individual_offer(deals, coupon_threshold, promotion_threshold):
    """Quantity offers go through the campaign queue, even above the threshold."""
    individual = [offer for offer in deals["offers"] if not offer["quantity_condition"]]
    return select_qualifying_offer({"offers": individual}, coupon_threshold, promotion_threshold)


def offer_signature(price, offer):
    return (f"{price}|{offer['type']}|{offer['pay_price']}|"
            f"{offer['saving']}|{offer['discount_percent']}|{offer['quantity']}")


def product_offers(deals, price, coupon_threshold, promotion_threshold, price_threshold):
    """Return the visible offers and the keys that qualify for a new alert."""
    visible = []
    triggers = {}
    coupons = {}
    for item in deals["offers"]:
        if item["quantity_condition"] or offer_rate(item) < 10:
            continue
        if "coupon" in item["type"]:
            # Amazon often prints the coupon and its resulting price together.
            previous = coupons.get(item["pay_price"])
            if previous is None or item["type"] == "you_pay_coupon":
                coupons[item["pay_price"]] = item
        else:
            visible.append(item)
    visible.extend(coupons.values())
    for item in visible:
        threshold = coupon_threshold if "coupon" in item["type"] else promotion_threshold
        if offer_rate(item) >= threshold:
            triggers["coupon|" + offer_signature(price, item)] = item
    drop = deals.get("price_drop")
    if drop and drop["discount_percent"] >= 10:
        visible.append(drop)
        if drop["discount_percent"] >= price_threshold:
            triggers[f"price_drop_80|{drop['discount_percent']:.2f}%"] = drop
    return sorted(visible, key=offer_rate, reverse=True), triggers


def product_caption(title, asin, price, offers):
    """Show independent payable amounts, without adding percentages together."""
    name = html.escape(" ".join(str(title).split())[:150])
    lines = [f"🛍️ <b>{name}</b>", f"السعر الحالي <b>{price:.2f} ريال</b>", ""]
    for item in offers:
        kind = item["type"]
        rate = item["discount_percent"]
        if kind == "price_drop":
            lines.append(f"📉 نزول السعر {rate:.2f}% · كان {item['reference_price']:.2f} ريال")
        elif kind == "spend_tier_promotion":
            lines.append(f"🛒 خصم {rate:.2f}% عند شراء {item['minimum_spend']:.2f} ريال")
        else:
            label = ("كوبون" if "coupon" in kind else "برايم" if kind == "prime_price_promotion"
                     else "عند الدفع" if kind == "checkout_promotion" else "عرض")
            lines.append(f"🏷️ {label} {rate:.2f}% · بعد الخصم <b>{item['pay_price']:.2f} ريال</b>")
    if len(offers) > 1:
        lines.append("كل خصم محسوب على حدة. الجمع حسب شروط أمازون.")
    lines.append(f'🔗 <a href="https://www.amazon.sa/dp/{asin}">رابط المنتج</a>')
    return "\n".join(lines)


def product_candidate(asin, title, price, deals, image_url, source, previous, thresholds):
    visible, triggers = product_offers(deals, price, *thresholds)
    pending = []
    for key, offer in triggers.items():
        kind, signature = key.split("|", 1)
        field = "last_alert_signature" if kind == "coupon" else "last_price_drop_80_signature"
        if previous.get(field) == signature:
            continue
        alert_kind = "price_drop" if kind == "price_drop_80" else (
            "coupon" if "coupon" in offer["type"] else "promotion")
        pending.append(ProductAlert(asin, kind, signature, title, price, offer, image_url,
                                    {**source, "alert_kind": alert_kind}))
    if not pending:
        return None
    pending.sort(key=lambda item: (-offer_rate(item.offer), item.key))
    first = pending[0]
    return ProductAlert(first.asin, first.kind, first.signature, title, price, first.offer,
                        image_url, first.source, tuple(visible), tuple(pending))


def inspect_product_alerts(batch):
    """Read the shared alert registry and current block state in one query."""
    from postgres_storage import _connect

    keys = [candidate.key for candidate in batch]
    asins = [candidate.asin for candidate in batch]
    with _connect() as connection:
        rows = connection.execute(
            """
            SELECT candidate.alert_key, block.asin IS NOT NULL AS blocked,
                (
                    original.alert_key IS NOT NULL
                    OR (
                        queued.alert_key IS NOT NULL
                        AND NOT (
                            queued.status IS NOT DISTINCT FROM 'reserved'
                            AND (queued.details ? 'delivery') IS FALSE
                            AND COALESCE(queued.reserved_at < now() - interval '30 minutes', false)
                        )
                    )
                ) AS duplicate
            FROM unnest(%s::text[], %s::text[]) AS candidate(alert_key, asin)
            LEFT JOIN public.product_blocks AS block ON block.asin = candidate.asin
            LEFT JOIN public.alert_registry AS original
                ON original.alert_key = candidate.alert_key AND original.status = 'sent'
            LEFT JOIN public.alert_registry AS queued ON queued.alert_key = %s || candidate.alert_key
            """,
            (keys, asins, PREFIX),
        ).fetchall()
    return {row["alert_key"]: row for row in rows}


class ProductAlertBuffer:
    """Let one background worker batch alert checks without blocking scan pages."""

    def __init__(self, enqueue, on_blocked, *, inspect=inspect_product_alerts, can_send=True,
                 batch_size=128, coalesce_seconds=0.4):
        self.enqueue = enqueue
        self.on_blocked = on_blocked
        self.inspect = inspect
        self.can_send = can_send
        self.batch_size = batch_size
        self.coalesce_seconds = coalesce_seconds
        self.queue = asyncio.Queue()
        self.seen = set()
        self.worker = None
        self.duplicates = 0
        self.blocked = 0
        self.enqueued = 0
        self.failures = 0
        self.sql_batches = 0
        self.sql_seconds = 0.0

    async def __aenter__(self):
        self.worker = asyncio.create_task(self._work())
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        if exc_type is not None:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        else:
            self.queue.put_nowait(None)
            await self.worker

    def submit(self, candidate):
        keys = {item.key for item in candidate.related or (candidate,)}
        if keys <= self.seen:
            self.duplicates += 1
            return
        self.seen.update(keys)
        self.queue.put_nowait(candidate)

    async def _work(self):
        while True:
            first = await self.queue.get()
            if first is None:
                return
            batch = [first]
            closing = False
            if self.queue.qsize() < self.batch_size - 1:
                await asyncio.sleep(self.coalesce_seconds)
            while len(batch) < self.batch_size and not self.queue.empty():
                candidate = self.queue.get_nowait()
                if candidate is None:
                    closing = True
                    break
                batch.append(candidate)
            await self._process(batch)
            if closing:
                return

    async def _process(self, batch):
        checks_for = [item for candidate in batch for item in candidate.related or (candidate,)]
        if self.inspect is None:
            checks = {candidate.key: {"blocked": False, "duplicate": False} for candidate in checks_for}
        else:
            started = monotonic()
            self.sql_batches += 1
            try:
                checks = await asyncio.to_thread(self.inspect, checks_for)
            except Exception as error:
                self.failures += len(batch)
                print(f"Telegram candidate checks failed for {len(batch)} alerts ({type(error).__name__}).")
                return
            finally:
                self.sql_seconds += monotonic() - started

        for candidate in batch:
            items = candidate.related or (candidate,)
            if any(item.key not in checks for item in items):
                self.failures += 1
                continue
            fresh = [item for item in items if not checks[item.key]["duplicate"]]
            if any(checks[item.key]["blocked"] for item in items):
                for item in items:
                    self.on_blocked(item)
                self.blocked += 1
            elif not fresh:
                self.duplicates += 1
            elif self.can_send:
                try:
                    primary = fresh[0]
                    offer = primary.offer
                    if candidate.visible:
                        offer = {**offer, "visible": candidate.visible, "keys": [item.key for item in fresh]}
                    queued = await asyncio.to_thread(
                        self.enqueue, primary.key, candidate.title, candidate.asin,
                        candidate.price, offer, candidate.image_url, primary.source,
                    )
                except Exception as error:
                    self.failures += 1
                    print(f"Could not queue alert for {candidate.asin} ({type(error).__name__}).")
                else:
                    if queued:
                        self.enqueued += 1
                    else:
                        self.duplicates += 1

    def summary(self):
        return (
            f"{len(self.seen)} distinct alert candidates, {self.sql_batches} registry/block batches "
            f"({self.sql_seconds:.2f}s batch lookup time), {self.duplicates} duplicates, "
            f"{self.blocked} blocked, {self.enqueued} queued, {self.failures} failures"
        )
