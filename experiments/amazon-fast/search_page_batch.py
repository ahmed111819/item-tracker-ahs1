"""Fetch a bounded group and cancel unused requests when a search stops."""

import asyncio
from contextlib import asynccontextmanager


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
async def page_batch(numbers, fetch):
    tasks = {number: asyncio.create_task(fetch(number)) for number in numbers}
    try:
        yield tasks
    finally:
        for task in tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
