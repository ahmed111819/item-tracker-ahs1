"""Own the tasks used for search prefetch and product processing."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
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
    """Process confirmed pages from every search through one bounded queue."""

    def __init__(self, workers, queue_size):
        self.worker_count = workers
        self.queue = asyncio.Queue(maxsize=queue_size)
        self.workers = []

    async def __aenter__(self):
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
                completion, _, _ = self.queue.get_nowait()
                completion.cancel()
                self.queue.task_done()

    async def submit(self, process, *args):
        completion = asyncio.get_running_loop().create_future()
        await self.queue.put((completion, process, args))
        return completion

    async def _worker(self):
        while True:
            completion, process, args = await self.queue.get()
            try:
                if completion.cancelled():
                    continue
                result = await process(*args)
                if not completion.done():
                    completion.set_result(result)
            except asyncio.CancelledError:
                completion.cancel()
                raise
            except Exception as error:
                if not completion.done():
                    completion.set_exception(error)
            finally:
                self.queue.task_done()
