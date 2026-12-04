"""Verify ordered browser page fetching without a connection to Amazon."""

import ast
import asyncio
import re
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from fast_search_fetch import is_category_entry, is_search_results_url
from scan_pagination import RepeatedPages, next_page_url
from search_page_batch import confirms_no_results, page_batch


HERE = Path(__file__).parent
BASE_URL = "https://www.amazon.sa/s?k=test"


async def no_sleep(_):
    pass


def search_loop(bot, fetch):
    source = ast.parse((HERE / f"scanner_amazon_sa_bot{bot}.py").read_text(encoding="utf-8"))
    nodes = [node for node in source.body if getattr(node, "name", None) in {
        "scan_one_search", "build_page_url", "MAX_PAGES_PER_SEARCH",
    }]
    state = {"scan_state": {}}
    processed = []

    async def finish_page(url, number, index, result, *, process_products):
        if process_products and result.get("listing_asins"):
            processed.append(number)

    namespace = dict(
        re=re, asyncio=SimpleNamespace(sleep=no_sleep), datetime=datetime,
        RepeatedPages=RepeatedPages, next_page_url=next_page_url, scan_one_page=fetch,
        tracking_data=state, record_event=lambda *a, **k: None, save_tracking=lambda: None,
        print=lambda *a, **k: None, BOT_ID=f"test-{bot}", is_category_entry=is_category_entry,
        is_search_results_url=is_search_results_url, page_batch=page_batch, finish_page=finish_page,
        report_page=lambda *a, **k: None, new_page_metrics=lambda: {},
        PAGE_WORKERS_PER_SEARCH=8, MAX_PAGES_PER_SEARCH=200,
    )
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "search_loop", "exec"), namespace)
    return namespace["scan_one_search"], state["scan_state"], processed


def page(number, *, asin=None, end=False, empty=False):
    products = set() if empty else {asin or str(number)}
    return dict(success=True, asins=products, listing_asins=products,
                next_href=f"/s?k=test&page={number + 1}", end_confirmed=end, empty=empty)


class OrderedBatchesTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_search_cancels_surplus_requests_and_processes_only_twenty_pages(self):
        for bot in (1, 2, 3):
            attempts = []
            cancelled = []
            active = peak = 0

            async def fetch(context, url, number, index, *, capture_only, **options):
                nonlocal active, peak
                self.assertTrue(capture_only)
                attempts.append(number)
                active += 1
                peak = max(peak, active)
                try:
                    await asyncio.sleep(10 if number > 20 else 0)
                    return page(number, end=number == 20)
                except asyncio.CancelledError:
                    cancelled.append(number)
                    raise
                finally:
                    active -= 1

            scan, states, processed = search_loop(bot, fetch)
            result = await asyncio.wait_for(scan(None, BASE_URL, 1), timeout=1)
            self.assertEqual(result[0], 20)
            self.assertEqual(processed, list(range(1, 21)))
            self.assertEqual(attempts, list(range(1, 25)))
            self.assertEqual(cancelled, list(range(21, 25)))
            self.assertEqual(peak, 8)
            self.assertEqual(states[BASE_URL]["total_pages"], 20)

    async def test_confirmed_empty_page_is_not_counted_or_processed(self):
        async def fetch(context, url, number, index, **options):
            return page(number, end=number == 21, empty=number == 21)

        scan, states, processed = search_loop(1, fetch)
        result = await scan(None, BASE_URL, 1)
        self.assertEqual(result[0], 20)
        self.assertEqual(processed, list(range(1, 21)))
        self.assertEqual(states[BASE_URL]["end_reason"], "CONFIRMED_EMPTY_END_PAGE")

    async def test_repeated_pages_do_not_process_duplicate_or_surplus_products(self):
        async def fetch(context, url, number, index, **options):
            return page(number, asin="same" if number >= 2 else "first")

        scan, states, processed = search_loop(2, fetch)
        await scan(None, BASE_URL, 1)
        self.assertEqual(processed, [1, 2])
        self.assertEqual(states[BASE_URL]["end_reason"], "REPEATED_RESULT_PAGES")

    async def test_page_limit_is_two_hundred_per_search(self):
        attempts = []

        async def fetch(context, url, number, index, **options):
            attempts.append(number)
            return page(number)

        scan, states, processed = search_loop(3, fetch)
        await scan(None, BASE_URL, 1)
        self.assertEqual(attempts, list(range(1, 201)))
        self.assertEqual(processed, attempts)
        self.assertEqual(states[BASE_URL]["end_reason"], "MAX_PAGES_SAFETY_CAP")

    def test_reliable_empty_signals_in_both_languages(self):
        self.assertTrue(confirms_no_results("No results found"))
        self.assertTrue(confirms_no_results("لم يتم العثور على نتائج"))
        self.assertFalse(confirms_no_results("HTTP 503"))


if __name__ == "__main__":
    unittest.main()
