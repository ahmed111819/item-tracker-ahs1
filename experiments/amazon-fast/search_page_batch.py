"""Own the tasks used for search prefetch and product processing."""

import asyncio
import json
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from random import uniform
from tempfile import TemporaryDirectory
from time import monotonic


def confirms_no_results(text):
    return any(marker in text.lower() for marker in (
        "no results for",
        "did not match any products",
        "no results found",
        "there are no results",
        "لا توجد نتائج",
        "لم يتم العثور على نتائج",
        "لم نجد أي نتائج",
    ))


@asynccontextmanager
async def page_tasks():
    tasks = {}
    try:
        yield tasks
    finally:
        for task in tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)


class PageRequestPacer:
    """Space page attempt starts across all search workers in one scanner."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.next_start = 0.0

    async def wait(self):
        async with self.lock:
            remaining = self.next_start - monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)
            self.next_start = monotonic() + uniform(1, 3)


class SearchTiming:
    """Accumulate phase times, which can overlap across page tasks."""

    def __init__(self):
        self.started = monotonic()
        self.seconds = dict.fromkeys(("fetch", "retry_wait", "product_queue", "products", "checkpoint"), 0.0)

    @contextmanager
    def measure(self, phase):
        started = monotonic()
        try:
            yield
        finally:
            self.seconds[phase] += monotonic() - started

    def summary(self):
        elapsed = monotonic() - self.started
        phases = ", ".join(f"{phase}={seconds:.2f}s" for phase, seconds in self.seconds.items())
        return f"elapsed={elapsed:.2f}s, cumulative overlapping phase times: {phases}"


class ProductPagePool:
    """Keep fetching while the product workers drain a disk-backed queue."""

    def __init__(self, workers, memory_pages):
        self.worker_count = workers
        self.memory_pages = memory_pages
        self.queue = asyncio.Queue()
        self.workers = []
        self.spool = None
        self.spooled_pages = 0

    async def __aenter__(self):
        self.spool = TemporaryDirectory(prefix="amazon-product-pages-")
        self.workers = [asyncio.create_task(self._worker()) for _ in range(self.worker_count)]
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                await self.queue.join()
        finally:
            for worker in self.workers:
                worker.cancel()
            await asyncio.gather(*self.workers, return_exceptions=True)
            while not self.queue.empty():
                completion, *_ = self.queue.get_nowait()
                completion.cancel()
                self.queue.task_done()
            self.spool.cleanup()

    def submit(self, process, number, result, process_products, queued_at):
        completion = asyncio.get_running_loop().create_future()
        snapshot_path = None
        if not process_products:
            result.pop("card_snapshots", None)
        elif self.queue.qsize() >= self.memory_pages and result.get("card_snapshots"):
            self.spooled_pages += 1
            snapshot_path = Path(self.spool.name) / f"{self.spooled_pages}.json"
            with snapshot_path.open("w", encoding="utf-8") as stream:
                json.dump(result["card_snapshots"], stream, ensure_ascii=False, separators=(",", ":"))
            del result["card_snapshots"]

        self.queue.put_nowait((completion, process, number, result, process_products, queued_at, snapshot_path))
        return completion

    async def _worker(self):
        while True:
            completion, process, number, result, process_products, queued_at, snapshot_path = await self.queue.get()
            try:
                if completion.cancelled():
                    continue
                if snapshot_path is not None:
                    with snapshot_path.open(encoding="utf-8") as stream:
                        result["card_snapshots"] = json.load(stream)
                processed = await process(number, result, process_products, queued_at)
                if not completion.done():
                    completion.set_result(processed)
            except asyncio.CancelledError:
                completion.cancel()
                raise
            except Exception as error:
                if not completion.done():
                    completion.set_exception(error)
            finally:
                if snapshot_path is not None:
                    with suppress(OSError):
                        snapshot_path.unlink(missing_ok=True)
                self.queue.task_done()
