"""Group live product-block lookups for the experimental Amazon scanners."""

import asyncio
from time import monotonic


def load_product_blocks_for_asins(asins):
    from postgres_storage import _connect

    with _connect() as connection:
        rows = connection.execute(
            "SELECT asin, mode, blocked_price, resume_price, created_at, status "
            "FROM public.product_blocks WHERE asin = ANY(%s)",
            (list(asins),),
        ).fetchall()
    return {row["asin"]: dict(row) for row in rows}


class ProductBlockLookup:
    """Share one in-flight bulk lookup per scanner, without caching block state."""

    def __init__(self, load=load_product_blocks_for_asins):
        self.load = load
        self.pending = {}
        self.worker = None
        self.requests = 0
        self.queries = 0
        self.query_seconds = 0.0

    async def get(self, asin):
        self.requests += 1
        completion = asyncio.get_running_loop().create_future()
        self.pending.setdefault(asin, []).append(completion)
        if self.worker is None:
            self.worker = asyncio.create_task(self._flush())
        return await completion

    async def _flush(self):
        batch = {}
        try:
            # Give cards already runnable on this event loop a chance to join.
            await asyncio.sleep(0)
            while self.pending:
                batch, self.pending = self.pending, {}
                self.queries += 1
                started = monotonic()
                try:
                    rows = await asyncio.to_thread(self.load, tuple(batch))
                except Exception as error:
                    for waiters in batch.values():
                        for completion in waiters:
                            if not completion.done():
                                completion.set_exception(error)
                else:
                    for asin, waiters in batch.items():
                        for completion in waiters:
                            if not completion.done():
                                completion.set_result(rows.get(asin))
                finally:
                    self.query_seconds += monotonic() - started
        except asyncio.CancelledError:
            for group in (batch, self.pending):
                for waiters in group.values():
                    for completion in waiters:
                        completion.cancel()
            self.pending.clear()
            raise
        finally:
            self.worker = None
