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
        self.seconds = dict.fromkeys(("fetch", "retry_wait", "products", "checkpoint"), 0.0)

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
