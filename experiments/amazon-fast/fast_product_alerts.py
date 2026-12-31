"""Buffer qualifying alerts away from the page processing workers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import monotonic

from deal_offer_rules import offer_rate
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

    @property
    def key(self):
        return f"{self.asin}|{self.kind}|{self.signature}"


def offer_signature(price, offer):
    return (f"{price}|{offer['type']}|{offer['pay_price']}|"
            f"{offer['saving']}|{offer['discount_percent']}|{offer['quantity']}")


def quantity_notices(deals, threshold):
    """Use the terms of the offer, independent of the changing unit price."""
    for offer in deals["offers"]:
        if not offer["quantity_condition"] or offer_rate(offer) >= threshold:
            continue
        kind = offer["type"]
        if kind == "quantity_cash_promotion":
            value = offer["saving"]
        elif kind == "bundle_offer":
            value = offer["pay_price"]
        else:
            value = offer["stated_discount_percent"]
        signature = f"{kind}|{offer['quantity']}|{value}|{offer.get('maximum_saving', '')}"
        yield signature, {**offer, "quantity_notice": True}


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
        if candidate.key in self.seen:
            self.duplicates += 1
            return
        self.seen.add(candidate.key)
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
        if self.inspect is None:
            checks = {candidate.key: {"blocked": False, "duplicate": False} for candidate in batch}
        else:
            started = monotonic()
            self.sql_batches += 1
            try:
                checks = await asyncio.to_thread(self.inspect, batch)
            except Exception as error:
                self.failures += len(batch)
                print(f"Telegram candidate checks failed for {len(batch)} alerts ({type(error).__name__}).")
                return
            finally:
                self.sql_seconds += monotonic() - started

        for candidate in batch:
            check = checks.get(candidate.key)
            if check is None:
                self.failures += 1
            elif check["blocked"]:
                self.on_blocked(candidate)
                self.blocked += 1
            elif check["duplicate"]:
                self.duplicates += 1
            elif self.can_send:
                try:
                    queued = await asyncio.to_thread(
                        self.enqueue, candidate.key, candidate.title, candidate.asin,
                        candidate.price, candidate.offer, candidate.image_url, candidate.source,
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
