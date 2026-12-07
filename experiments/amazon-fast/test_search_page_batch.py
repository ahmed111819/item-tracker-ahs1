"""Verify ordered browser page fetching without a connection to Amazon."""

import ast
import asyncio
import gzip
import json
import re
import subprocess
import unittest
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fast_product_alerts import ProductAlert, ProductAlertBuffer
from amazon_recovery import AMAZON_HOME, PROBE_URL, check_recovery, probe_page
from fast_tracking_state import (
    SAVE_SNAPSHOT, SNAPSHOT_CHUNK, SNAPSHOT_INFO, SnapshotReader,
    probe_snapshot_read, read_snapshot, save_state, snapshot_transfer,
)
from fast_search_fetch import FastSearchSession, fetch_search_page, is_category_entry, is_search_results_url
from fast_search_probe import ProbeAccessDenied, first_page_failure, request_probe_page
from run_fast_scanner import STARTUP_TIMEOUT, wait_for_start
from scan_pagination import RepeatedPages, next_page_url
from search_retry_rounds import (
    ACCESS_DENIED, ACCESS_PAUSED, AMAZON_APOLOGY, MAX_SEARCH_ATTEMPTS, SERVICE_PAUSED, AccessDenials,
    is_amazon_apology, mark_scan_phase, retry_deadline, retry_unfinished_searches, wait_for_first_passes,
)
from search_page_batch import PageRequestPacer, ProductPagePool, SearchTiming, confirms_no_results, page_tasks


HERE = Path(__file__).parent
BASE_URL = "https://www.amazon.sa/s?k=test"


def search_loop(bot, fetch, process=None, *, max_concurrent_pages=8):
    source = ast.parse((HERE / f"scanner_amazon_sa_bot{bot}.py").read_text(encoding="utf-8"))
    nodes = [node for node in source.body if getattr(node, "name", None) in {
        "scan_one_search", "build_page_url",
    }]
    state = {"scan_state": {}}
    processed = []

    async def finish_page(url, number, index, result, *, process_products):
        if process_products and result.get("listing_asins"):
            processed.append(number)
            if process is not None:
                await process(number)

    async def save_tracking():
        pass

    namespace = dict(
        re=re, asyncio=asyncio, datetime=datetime, time=SimpleNamespace(monotonic=monotonic),
        RepeatedPages=RepeatedPages, next_page_url=next_page_url, scan_one_page=fetch,
        tracking_data=state, record_event=lambda *a, **k: None, save_tracking=save_tracking,
        print=lambda *a, **k: None, BOT_ID=f"test-{bot}", is_category_entry=is_category_entry,
        is_search_results_url=is_search_results_url, page_tasks=page_tasks, finish_page=finish_page,
        report_page=lambda *a, **k: None, new_page_metrics=lambda: {},
        SearchTiming=SearchTiming, ACCESS_DENIED=ACCESS_DENIED, ACCESS_PAUSED=ACCESS_PAUSED,
        AMAZON_APOLOGY=AMAZON_APOLOGY,
        SERVICE_PAUSED=SERVICE_PAUSED,
        MAX_SEARCH_ATTEMPTS=MAX_SEARCH_ATTEMPTS, PAGE_WORKERS_PER_SEARCH=8, MAX_PAGES_PER_SEARCH=200,
        MAX_CONCURRENT_PAGES=max_concurrent_pages,
    )
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "search_loop", "exec"), namespace)
    async def scan(*args, product_pool=None, **kwargs):
        if product_pool is not None:
            return await namespace["scan_one_search"](*args, product_pool=product_pool, **kwargs)
        async with ProductPagePool(workers=4, memory_pages=16) as product_pool:
            finish = await namespace["scan_one_search"](*args, product_pool=product_pool, **kwargs)
            return await finish()

    return scan, state["scan_state"], processed


def page(number, *, asin=None, end=False, empty=False):
    products = set() if empty else {asin or str(number)}
    return dict(success=True, asins=products, listing_asins=products,
                next_href=f"/s?k=test&page={number + 1}", end_confirmed=end, empty=empty)


class OrderedBatchesTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_page_limit_avoids_speculative_fetch_after_confirmed_end(self):
        for bot in (1, 2, 3):
            requested = []

            async def fetch(*args, **kwargs):
                requested.append(args[2])
                return page(args[2], end=True)

            scan, states, processed = search_loop(bot, fetch, max_concurrent_pages=1)
            await scan(None, BASE_URL, 1)
            self.assertEqual(requested, [1])
            self.assertEqual(processed, [1])
            self.assertTrue(states[BASE_URL]["completed"])

    async def test_card_errors_keep_search_partial(self):
        async def fetch(*args, **kwargs):
            return {**page(args[2], end=True), "processing_errors": 2}

        for bot in (1, 2, 3):
            scan, states, _ = search_loop(bot, fetch)
            await scan(None, BASE_URL, 1)
            self.assertEqual(states[BASE_URL]["end_reason"], "PRODUCT_PROCESSING_ERRORS")
            self.assertEqual(states[BASE_URL]["processing_errors"], 2)
            self.assertFalse(states[BASE_URL]["completed"])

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
            self.assertEqual(attempts, list(range(1, len(attempts) + 1)))
            self.assertLessEqual(len(attempts), 27)
            self.assertGreater(len(attempts), 20)
            self.assertEqual(cancelled, attempts[20:])
            self.assertEqual(peak, 8)
            self.assertEqual(states[BASE_URL]["total_pages"], 20)

    async def test_refills_fetches_while_four_pages_are_processing(self):
        for bot in (1, 2, 3):
            next_requests_started = asyncio.Event()
            processing_ready = asyncio.Event()
            active = peak = 0

            async def fetch(context, url, number, index, **options):
                if number == 12:
                    await processing_ready.wait()
                    next_requests_started.set()
                await asyncio.sleep(0)
                return page(number, end=number == 12)

            async def process(number):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                if active == 4:
                    processing_ready.set()
                await next_requests_started.wait()
                active -= 1

            scan, states, processed = search_loop(bot, fetch, process)
            result = await asyncio.wait_for(scan(None, BASE_URL, 1), timeout=1)
            self.assertEqual(result[0], 12)
            self.assertEqual(processed, list(range(1, 13)))
            self.assertEqual(peak, 4)
            self.assertEqual(states[BASE_URL]["end_reason"], "AMAZON_NEXT_DISABLED")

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
            return {**page(number, asin="same" if number >= 2 else "first"), "next_href": None}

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

    async def test_page_attempts_share_random_start_spacing(self):
        clock = 100.0
        starts = []

        async def advance(seconds):
            nonlocal clock
            clock += seconds

        async def request(pacer):
            await pacer.wait()
            starts.append(clock)

        with (
            patch("search_page_batch.monotonic", side_effect=lambda: clock),
            patch("search_page_batch.asyncio.sleep", side_effect=advance),
            patch("search_page_batch.uniform", side_effect=[1, 3, 1.5, 2]) as sample,
        ):
            pacer = PageRequestPacer()
            await asyncio.gather(*(request(pacer) for _ in range(4)))

        self.assertEqual(starts, [100, 101, 104, 105.5])
        self.assertEqual([call.args for call in sample.call_args_list], [(1, 3)] * 4)

    async def test_retry_wait_releases_the_shared_fetch_slot(self):
        for bot in (1, 2, 3):
            retry_wait = asyncio.Event()
            allow_retry = asyncio.Event()
            attempts = []

            async def fetch(fast_page, url):
                attempts.append(url)
                throttled = len(attempts) == 1
                return {
                    "status": 503 if throttled else 200,
                    "title": "Search",
                    "body": "",
                    "cards": [] if throttled else [{"asin": url}],
                    "next_state": "enabled",
                    "next_href": "",
                    "next_disabled": False,
                    "next_exists": True,
                    "url": url,
                }

            async def pause(seconds):
                self.assertEqual(seconds, 30)
                retry_wait.set()
                await allow_retry.wait()

            source = ast.parse((HERE / f"scanner_amazon_sa_bot{bot}.py").read_text(encoding="utf-8"))
            func = next(node for node in source.body if getattr(node, "name", None) == "_scan_one_page")
            timing = SearchTiming()
            namespace = dict(
                asyncio=SimpleNamespace(sleep=pause), time=SimpleNamespace(monotonic=monotonic),
                nullcontext=nullcontext, PAGE_SEMAPHORE=asyncio.Semaphore(1), PAGE_PACER=None, AMAZON_ACCESS=AccessDenials(),
                MAX_ATTEMPTS_PER_PAGE=2, RETRY_DELAYS_SECONDS=[30],
                fetch_search_page=fetch, confirms_no_results=confirms_no_results,
                is_amazon_apology=is_amazon_apology, AMAZON_APOLOGY=AMAZON_APOLOGY,
                SERVICE_PAUSED=SERVICE_PAUSED,
                print=lambda *a, **k: None,
            )
            exec(compile(ast.Module(body=[func], type_ignores=[]), "page_attempt", "exec"), namespace)
            load_page = namespace["_scan_one_page"]
            waiting = asyncio.create_task(load_page(
                None, BASE_URL, 2, 1, "page-2", fast_page=object(), timings=timing,
            ))
            try:
                await asyncio.wait_for(retry_wait.wait(), timeout=1)
                fresh = await asyncio.wait_for(load_page(
                    None, BASE_URL, 3, 2, "page-3", fast_page=object(), timings=timing,
                ), timeout=1)
                self.assertTrue(fresh["success"])
                self.assertEqual(attempts, ["page-2", "page-3"])
                allow_retry.set()
                retried = await asyncio.wait_for(waiting, timeout=1)
                self.assertTrue(retried["success"])
                self.assertEqual(attempts, ["page-2", "page-3", "page-2"])
            finally:
                if not waiting.done():
                    waiting.cancel()
                    await asyncio.gather(waiting, return_exceptions=True)

    async def test_product_pool_spills_full_queue_without_blocking_submission(self):
        first_started = asyncio.Event()
        allow_processing = asyncio.Event()

        async def process(number, result, process_products, queued_at):
            self.assertEqual(result["card_snapshots"], [{"asin": str(number)}])
            if number == 1:
                first_started.set()
                await allow_processing.wait()
            return number

        async with ProductPagePool(workers=1, memory_pages=1) as pool:
            spool = Path(pool.spool.name)
            first = pool.submit(process, 1, {"card_snapshots": [{"asin": "1"}]}, True, 0)
            try:
                await asyncio.wait_for(first_started.wait(), timeout=1)
                second = pool.submit(process, 2, {"card_snapshots": [{"asin": "2"}]}, True, 0)
                third = pool.submit(process, 3, {"card_snapshots": [{"asin": "3"}]}, True, 0)
                self.assertFalse(first.done())
                self.assertFalse(second.done())
                self.assertFalse(third.done())
                self.assertEqual(pool.spooled_pages, 1)
                self.assertEqual(len(list(spool.iterdir())), 1)
            finally:
                allow_processing.set()
            self.assertEqual(await asyncio.gather(first, second, third), [1, 2, 3])
        self.assertFalse(spool.exists())

    async def test_next_search_fetches_before_previous_search_finishes_processing(self):
        for bot in (1, 2, 3):
            allow_processing = asyncio.Event()
            fetched = []

            async def fetch(context, url, number, index, **options):
                fetched.append((url, number))
                result = page(number, end=number == 3)
                result["card_snapshots"] = [{"asin": str(number)}]
                return result

            async def process(number):
                await allow_processing.wait()

            scan, states, processed = search_loop(bot, fetch, process)
            other = f"{BASE_URL}-other"
            async with ProductPagePool(workers=1, memory_pages=1) as pool:
                try:
                    first = await asyncio.wait_for(scan(None, BASE_URL, 1, product_pool=pool), timeout=1)
                    second = await asyncio.wait_for(scan(None, other, 2, product_pool=pool), timeout=1)
                    self.assertTrue(all((other, number) in fetched for number in range(1, 4)))
                    self.assertEqual(processed, [1])
                    self.assertFalse(states[BASE_URL]["completed"])
                    self.assertFalse(states[other]["completed"])
                    self.assertGreater(pool.spooled_pages, 0)
                finally:
                    allow_processing.set()
                results = await asyncio.gather(first(), second())
                self.assertEqual([result[0] for result in results], [3, 3])
                self.assertEqual(processed, [1, 2, 3, 1, 2, 3])
                self.assertTrue(states[BASE_URL]["completed"])
                self.assertTrue(states[other]["completed"])

    async def test_repeated_guessed_page_switches_to_confirmed_next_without_retry_round(self):
        for bot in (1, 2, 3):
            calls = []

            async def fetch(context, url, number, index, **options):
                override = options.get("page_url_override")
                calls.append((number, override))
                asin = "2" if number == 3 and not override else str(number)
                result = page(number, asin=asin, end=number == 5)
                result["next_href"] += "&source=next"
                return result

            scan, states, processed = search_loop(bot, fetch)
            result = await scan(None, BASE_URL, 1)
            self.assertEqual(result[0], 5)
            self.assertEqual(processed, [1, 2, 3, 4, 5])
            self.assertIn((3, None), calls)
            for number in (3, 4, 5):
                self.assertIn((number, f"{BASE_URL}&page={number}&source=next"), calls)
            self.assertTrue(states[BASE_URL]["completed"])

    async def test_deferred_search_resumes_from_failed_page_and_scans_the_tail(self):
        for bot in (1, 2, 3):
            attempted = []
            failing = True
            canonical = "https://www.amazon.sa/s?k=test&page=3"

            async def fetch(context, url, number, index, **options):
                self.assertEqual(options["attempt_limit"], 1)
                attempted.append((number, options.get("page_url_override")))
                if failing and number == 3:
                    return {"success": False, "failure_reason": "HTTP 503"}
                return page(number, end=number == 5)

            scan, states, processed = search_loop(bot, fetch)
            prefix = await scan(None, BASE_URL, 1)
            self.assertEqual(prefix[0], 2)
            self.assertEqual(states[BASE_URL]["next_page"], 3)
            self.assertEqual(states[BASE_URL]["deferred_next_url"], canonical)
            self.assertEqual([number for number, _ in attempted].count(3), 1)

            failing = False
            attempted.clear()
            suffix = await scan(None, BASE_URL, 1, attempt=2, resume=states[BASE_URL])
            self.assertEqual(attempted[0], (3, canonical))
            self.assertEqual(suffix[0], 3)
            self.assertEqual(processed, [1, 2, 3, 4, 5])
            self.assertEqual(states[BASE_URL]["total_pages"], 5)
            self.assertTrue(states[BASE_URL]["completed"])

    async def test_live_probe_recovers_on_last_retry_and_honors_retry_after(self):
        throttled = {"status": 503, "retry_after": "350"}
        unavailable = {"status": 503}
        success = {"status": 200, "cards": [{"asin": "B000000001"}]}
        request = AsyncMock(side_effect=[throttled, TimeoutError(), unavailable, unavailable, success])
        with patch("fast_search_probe.asyncio.sleep", new_callable=AsyncMock) as sleep:
            self.assertIs(await request_probe_page(request, "Page 1"), success)
        self.assertEqual(request.await_count, 5)
        self.assertEqual([call.args for call in sleep.await_args_list], [(351,), (10,), (15,), (20,)])

    async def test_live_probe_stops_after_four_retries(self):
        request = AsyncMock(return_value={"status": 503})
        with (
            patch("fast_search_probe.asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertRaisesRegex(RuntimeError, "HTTP 503 .*5/5"),
        ):
            await request_probe_page(request, "Page 1")
        self.assertEqual(request.await_count, 5)
        self.assertEqual(sleep.await_count, 4)

    async def test_live_probe_retries_202_missing_responses_and_incomplete_pages(self):
        success = {"status": 200, "cards": [{"asin": "B000000001", "title": "Test product"}]}
        request = AsyncMock(side_effect=[
            {"status": 202}, None, {"status": 200, "cards": []}, OSError(), success,
        ])
        with patch("fast_search_probe.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await request_probe_page(
                request, "Page 1", validate=first_page_failure, retry_errors=(OSError,),
            )
        self.assertIs(result, success)
        self.assertEqual(request.await_count, 5)
        self.assertEqual([call.args for call in sleep.await_args_list], [(5,), (10,), (15,), (20,)])

    async def test_live_probe_quits_on_an_explicit_challenge(self):
        request = AsyncMock(return_value={"status": 202, "waf_action": "challenge"})
        with (
            patch("fast_search_probe.asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertRaisesRegex(ProbeAccessDenied, "HTTP 202"),
        ):
            await request_probe_page(request, "Amazon home")
        request.assert_awaited_once()
        sleep.assert_not_awaited()

    async def test_live_probe_quits_on_access_denial(self):
        request = AsyncMock(return_value={"status": 403})
        with (
            patch("fast_search_probe.asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertRaisesRegex(RuntimeError, "HTTP 403"),
        ):
            await request_probe_page(request, "Page 1")
        request.assert_awaited_once()
        sleep.assert_not_awaited()

    async def test_retry_rounds_only_revisit_failed_links_up_to_four_retries(self):
        deferred = {"stuck", "recoverable"}
        waves = []
        delays = []

        async def fake_sleep(seconds):
            delays.append(seconds)

        async def run_round(links, attempt):
            waves.append((links, attempt))
            deferred.discard("recoverable")

        with patch("search_retry_rounds.asyncio.sleep", new=fake_sleep):
            await retry_unfinished_searches(
                ["done", "stuck", "recoverable"], deferred.__contains__, run_round,
            )
        self.assertEqual(waves, [(["stuck", "recoverable"], 2), (["stuck"], 3), (["stuck"], 4), (["stuck"], 5)])
        self.assertEqual(delays, [5, 10, 15, 20])

    async def test_apologies_use_the_same_bounded_retry_rounds(self):
        waves = []

        async def run_round(links, attempt):
            waves.append((links, attempt))

        with patch("search_retry_rounds.asyncio.sleep", new_callable=AsyncMock) as sleep:
            await retry_unfinished_searches(
                ["done", "apology", "error"], lambda job: job == "error", run_round,
                is_apology=lambda job: job == "apology",
            )
        self.assertEqual(waves, [(["apology", "error"], attempt) for attempt in (2, 3, 4, 5)])
        self.assertEqual([call.args for call in sleep.await_args_list], [(5,), (10,), (15,), (20,)])

    async def test_apology_retry_fetches_only_the_failed_page_if_it_still_fails(self):
        for bot in (1, 2, 3):
            requests = []

            async def fetch(*args, **kwargs):
                requests.append(args[2])
                return {"success": False, "end_reason": AMAZON_APOLOGY, "failure_reason": "Amazon apology page"}

            scan, states, _ = search_loop(bot, fetch)
            await scan(None, BASE_URL, 1, attempt=2, resume={"next_page": 1, "end_reason": AMAZON_APOLOGY})
            self.assertEqual(requests, [1])
            self.assertEqual(states[BASE_URL]["end_reason"], AMAZON_APOLOGY)
            self.assertFalse(states[BASE_URL]["completed"])

    def test_apology_classification_preserves_http_errors_and_challenges(self):
        self.assertTrue(is_amazon_apology(200, 0, "نعتذر", "حدث خطأ"))
        self.assertFalse(is_amazon_apology(200, 0, "نعتذر", "Robot check"))
        self.assertFalse(is_amazon_apology(403, 0, "نعتذر", "حدث خطأ"))
        self.assertFalse(is_amazon_apology(200, 24, "نعتذر", "حدث خطأ"))

    def test_503_without_retry_after_does_not_pause_a_round(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"FAST_SCAN_PHASE_DIR": directory}):
            for _ in range(4):
                self.assertFalse(AccessDenials().record_retry_after(None))
            self.assertIsNone(AccessDenials().stop_reason("next link"))
            self.assertFalse((Path(directory) / "service-paused").exists())

    def test_503_retry_after_pauses_immediately_and_records_deadline(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"FAST_SCAN_PHASE_DIR": directory}):
            with patch("search_retry_rounds.time", return_value=100):
                self.assertTrue(AccessDenials().record_retry_after("600"))
            self.assertTrue((Path(directory) / "retry-after-701").exists())
            self.assertEqual(AccessDenials().stop_reason("next link"), SERVICE_PAUSED)
        self.assertEqual(retry_deadline("Thu, 01 Jan 1970 00:02:00 GMT", 100), 120)
        self.assertEqual(retry_deadline("invalid", 100), 0)

    async def test_recovery_waits_then_runs_only_one_probe_and_requires_products(self):
        called = []

        async def probe():
            called.append(True)
            return 503, 0, "600"

        self.assertEqual(await check_recovery(120, probe, now=lambda: 100), 120)
        self.assertEqual(called, [])
        self.assertEqual(await check_recovery(120, probe, now=lambda: 120), 721)
        self.assertEqual(called, [True])

        async def healthy():
            return 200, 1, None

        self.assertEqual(await check_recovery(120, healthy, now=lambda: 120), 0)

    async def test_recovery_uses_one_fast_search_after_a_healthy_home_page(self):
        home = SimpleNamespace(status=200, headers={})
        page = SimpleNamespace(goto=AsyncMock(return_value=home), title=AsyncMock(return_value="Amazon.sa"))
        result = {"status": 200, "cards": [{"asin": "B012345678"}, {"asin": ""}], "retry_after": None}
        with patch("amazon_recovery.fetch_search_page", new_callable=AsyncMock, return_value=result) as fetch:
            self.assertEqual(await probe_page(page), (200, 1, None))
            fetch.assert_awaited_once_with(page, PROBE_URL)
            page.goto.assert_awaited_once_with(AMAZON_HOME, wait_until="domcontentloaded", timeout=20000)

            fetch.reset_mock()
            page.goto.return_value = SimpleNamespace(status=503, headers={"retry-after": "600"})
            self.assertEqual(await probe_page(page), (503, 0, "600"))
            fetch.assert_not_awaited()

    async def test_retry_gate_waits_for_all_three_scanners(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"FAST_SCAN_PHASE_DIR": directory}):
            mark_scan_phase("fast-test-bot1", "ready")
            mark_scan_phase("fast-test-bot2", "ready")
            checked = asyncio.Event()
            continue_checking = asyncio.Event()

            async def fake_sleep(seconds):
                checked.set()
                await continue_checking.wait()

            with patch("search_retry_rounds.asyncio.sleep", new=fake_sleep):
                waiting = asyncio.create_task(wait_for_first_passes())
                try:
                    await asyncio.wait_for(checked.wait(), timeout=1)
                    self.assertFalse(waiting.done())
                    mark_scan_phase("fast-test-bot3", "ready")
                    continue_checking.set()
                    await asyncio.wait_for(waiting, timeout=1)
                finally:
                    if not waiting.done():
                        waiting.cancel()
                        await asyncio.gather(waiting, return_exceptions=True)

    async def test_explicit_403_refuses_more_requests_for_the_same_link(self):
        for bot in (1, 2, 3):
            calls = []

            async def fetch(fast_page, url):
                calls.append(url)
                return {
                    "status": 403, "url": url, "title": "", "body": "", "cards": [],
                    "next_state": "unknown", "next_href": "", "next_disabled": False, "next_exists": False,
                }

            source = ast.parse((HERE / f"scanner_amazon_sa_bot{bot}.py").read_text(encoding="utf-8"))
            func = next(node for node in source.body if getattr(node, "name", None) == "_scan_one_page")
            namespace = dict(
                time=SimpleNamespace(monotonic=monotonic), nullcontext=nullcontext,
                PAGE_SEMAPHORE=asyncio.Semaphore(1), PAGE_PACER=None, AMAZON_ACCESS=AccessDenials(),
                ACCESS_DENIED=ACCESS_DENIED, ACCESS_PAUSED=ACCESS_PAUSED, SERVICE_PAUSED=SERVICE_PAUSED,
                MAX_ATTEMPTS_PER_PAGE=4,
                fetch_search_page=fetch, print=lambda *a, **k: None,
            )
            exec(compile(ast.Module(body=[func], type_ignores=[]), "page_attempt", "exec"), namespace)
            load_page = namespace["_scan_one_page"]
            first = await load_page(None, BASE_URL, 2, 1, "page-2", fast_page=object())
            later = await load_page(None, BASE_URL, 3, 1, "page-3", fast_page=object())
            self.assertEqual(calls, ["page-2"])
            self.assertFalse(first["success"])
            self.assertEqual([first["end_reason"], later["end_reason"]], [ACCESS_DENIED, ACCESS_DENIED])

    async def test_three_different_denied_links_pause_all_scanners_and_retry_waits(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"FAST_SCAN_PHASE_DIR": directory}):
            first, second, third = AccessDenials(), AccessDenials(), AccessDenials()
            first.record("url-1")
            second.record("url-1")
            second.record("url-2")
            self.assertFalse(third.stopped())
            self.assertEqual(first.stop_reason("url-1"), ACCESS_DENIED)
            retries = []

            async def pause_during_wait(seconds):
                self.assertLessEqual(seconds, 1)
                third.record("url-3")

            async def run_round(*args):
                retries.append(args)

            with patch("search_retry_rounds.asyncio.sleep", new=pause_during_wait):
                await retry_unfinished_searches(["url-4"], lambda url: True, run_round, access_denials=first)

            self.assertEqual(retries, [])
            self.assertEqual(second.stop_reason("url-4"), ACCESS_PAUSED)

    async def test_denied_link_keeps_the_successful_prefix_and_reports_the_stop(self):
        async def fetch(context, url, number, index, **options):
            if number == 3:
                return {"success": False, "failure_reason": "HTTP 403", "end_reason": ACCESS_DENIED}
            return page(number)

        scan, states, processed = search_loop(1, fetch)
        result = await scan(None, BASE_URL, 1)
        self.assertEqual(result[0], 2)
        self.assertEqual(processed, [1, 2])
        self.assertEqual(states[BASE_URL]["end_reason"], ACCESS_DENIED)
        self.assertEqual(states[BASE_URL]["next_page"], 3)
        self.assertFalse(states[BASE_URL]["completed"])

    async def test_alert_buffer_batches_candidates_without_waiting_in_the_producer(self):
        started = asyncio.Event()
        release = asyncio.Event()
        inspections = []
        enqueued = []
        remembered = []

        def inspect(batch):
            inspections.append([candidate.key for candidate in batch])
            return {
                candidate.key: {"blocked": candidate.asin == "blocked", "duplicate": candidate.asin == "sent"}
                for candidate in batch
            }

        def enqueue(key, *args):
            enqueued.append(key)
            return True

        async def in_test_thread(function, *args):
            if function is inspect:
                started.set()
                await release.wait()
            return function(*args)

        def candidate(asin):
            return ProductAlert(asin, "coupon", "sig", "Product", 20, {}, None)

        with patch("fast_product_alerts.asyncio.to_thread", new=in_test_thread):
            async with ProductAlertBuffer(
                enqueue, remembered.append, inspect=inspect, coalesce_seconds=0,
            ) as buffer:
                buffer.submit(candidate("blocked"))
                buffer.submit(candidate("sent"))
                buffer.submit(candidate("new"))
                buffer.submit(candidate("new"))
                try:
                    await asyncio.wait_for(started.wait(), timeout=1)
                    buffer.submit(candidate("later"))
                    self.assertEqual(enqueued, [])
                finally:
                    release.set()

        self.assertEqual(inspections, [["blocked|coupon|sig", "sent|coupon|sig", "new|coupon|sig"], ["later|coupon|sig"]])
        self.assertEqual([alert.asin for alert in remembered], ["blocked"])
        self.assertEqual(enqueued, ["new|coupon|sig", "later|coupon|sig"])
        self.assertEqual((buffer.sql_batches, buffer.duplicates, buffer.blocked, buffer.enqueued), (2, 2, 1, 2))

    async def test_alert_buffer_skips_sending_if_registry_check_failed(self):
        def inspect(batch):
            raise OSError("database not ready")

        async def in_test_thread(function, *args):
            return function(*args)

        enqueued = []
        with patch("fast_product_alerts.asyncio.to_thread", new=in_test_thread):
            async with ProductAlertBuffer(
                enqueued.append, lambda candidate: None, inspect=inspect, coalesce_seconds=0,
            ) as buffer:
                buffer.submit(ProductAlert("new", "coupon", "sig", "Product", 20, {}, None))
        self.assertEqual(enqueued, [])
        self.assertEqual(buffer.failures, 1)

    async def test_concurrent_fetches_share_one_recovery_from_navigation(self):
        moved = asyncio.Event()
        peers_failed = asyncio.Event()
        pending_errors = 0
        waits = []

        async def evaluate(script, url):
            nonlocal pending_errors
            if not moved.is_set():
                pending_errors += 1
                if pending_errors == 2:
                    peers_failed.set()
                raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation.")
            return {"status": 200, "url": url}

        async def ready(*args, **kwargs):
            waits.append((args, kwargs))
            await peers_failed.wait()
            moved.set()

        async def title():
            return "Amazon.sa"

        page = SimpleNamespace(
            url="https://www.amazon.sa/", evaluate=evaluate, wait_for_load_state=ready, title=title,
        )
        session = FastSearchSession(page)
        urls = [BASE_URL, BASE_URL + "&page=2"]
        results = await asyncio.wait_for(
            asyncio.gather(*(fetch_search_page(session, url) for url in urls)), timeout=1,
        )
        self.assertEqual(results, [{"status": 200, "url": url} for url in urls])
        self.assertEqual(len(waits), 1)
        self.assertEqual(session.generation, 1)

    async def test_denied_response_never_restarts_fetch_session(self):
        calls = []

        async def evaluate(script, url):
            calls.append(url)
            return {"status": 403}

        page = SimpleNamespace(url="https://www.amazon.sa/", evaluate=evaluate)
        result = await fetch_search_page(FastSearchSession(page), BASE_URL)
        self.assertEqual(result, {"status": 403})
        self.assertEqual(calls, [BASE_URL])

    async def test_recovery_does_not_fetch_from_a_captcha_document(self):
        async def evaluate(script, url):
            raise RuntimeError("Page.evaluate: Execution context was destroyed.")

        async def ready(*args, **kwargs):
            page.url = "https://www.amazon.sa/errors/validateCaptcha"

        page = SimpleNamespace(url="https://www.amazon.sa/", evaluate=evaluate, wait_for_load_state=ready)
        with self.assertRaisesRegex(RuntimeError, "navigated away"):
            await fetch_search_page(FastSearchSession(page), BASE_URL)

    def test_initialization_timeout_terminates_only_unstarted_scanner(self):
        marker = Mock()
        marker.exists.return_value = False
        scanner = Mock()
        scanner.wait.side_effect = [subprocess.TimeoutExpired("scanner", 1), 0]
        with patch("run_fast_scanner.time.monotonic", side_effect=[0, STARTUP_TIMEOUT - 1, STARTUP_TIMEOUT]):
            self.assertEqual(wait_for_start(scanner, marker, "fast-test-bot1"), 1)
        scanner.terminate.assert_called_once()
        scanner.kill.assert_not_called()

    def test_initialized_scanner_has_no_startup_deadline(self):
        marker = Mock()
        marker.exists.return_value = True
        scanner = Mock()
        scanner.wait.return_value = 0
        self.assertEqual(wait_for_start(scanner, marker, "fast-test-bot1"), 0)
        scanner.wait.assert_called_once_with()
        scanner.terminate.assert_not_called()

    async def test_large_snapshot_transfers_wait_for_each_other_and_release_on_cancel(self):
        busy = False
        blocked = asyncio.Event()
        first_started = asyncio.Event()
        later_started = asyncio.Event()
        lock_paths = []

        def flock(lock, flags):
            nonlocal busy
            lock_paths.append(lock.name)
            if flags == 8:
                busy = False
            elif busy:
                blocked.set()
                raise BlockingIOError()
            else:
                busy = True

        async def first():
            async with snapshot_transfer(SNAPSHOT_CHUNK):
                first_started.set()
                await asyncio.Event().wait()

        async def later():
            async with snapshot_transfer(SAVE_SNAPSHOT):
                later_started.set()

        fake_fcntl = SimpleNamespace(flock=flock, LOCK_EX=2, LOCK_NB=4, LOCK_UN=8)
        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {"FAST_SCAN_PHASE_DIR": directory}),
            patch.dict("sys.modules", {"fcntl": fake_fcntl}),
        ):
            first_task = asyncio.create_task(first())
            await asyncio.wait_for(first_started.wait(), 2)
            later_task = asyncio.create_task(later())
            try:
                await asyncio.wait_for(blocked.wait(), 2)
                self.assertFalse(later_started.is_set())
                async with snapshot_transfer(SNAPSHOT_INFO):
                    self.assertTrue(busy)
                first_task.cancel()
                await asyncio.gather(first_task, return_exceptions=True)
                await asyncio.wait_for(later_task, 2)
                self.assertTrue(later_started.is_set())
                self.assertFalse(busy)
            finally:
                first_task.cancel()
                later_task.cancel()
                await asyncio.gather(first_task, later_task, return_exceptions=True)
            self.assertEqual({Path(name) for name in lock_paths}, {Path(directory) / "postgres-snapshot.lock"})

    async def test_tracking_snapshot_reconnects_and_retries_only_the_stalled_chunk(self):
        packed = gzip.compress(json.dumps({"products": {"B012345678": {"current_price": 12}}}).encode())
        calls = []
        closed = []
        connections = 0
        case = self

        class Connection:
            def __init__(self, number):
                self.number = number

            async def execute(self, statement, parameters, *, binary):
                case.assertEqual(binary, statement == SNAPSHOT_CHUNK)
                if statement == SNAPSHOT_INFO:
                    row = {"size": len(packed), "version": "10", "row_id": "(0,1)"}
                else:
                    offset, length, bot, version, row_id = parameters
                    case.assertEqual((bot, version, row_id), ("fast-test-bot2", "10", "(0,1)"))
                    calls.append((self.number, offset))
                    if self.number == 1 and offset == 9:
                        await asyncio.Event().wait()
                    row = {"chunk": packed[offset - 1:offset - 1 + length]}
                return SimpleNamespace(fetchone=lambda: completed(row))

            async def close(self):
                closed.append(self.number)

        async def completed(row):
            return row

        async def connect():
            nonlocal connections
            connections += 1
            return Connection(connections)

        with (
            patch("fast_tracking_state.CHUNK_BYTES", 8),
            patch("fast_tracking_state.READ_TIMEOUT", 0.05),
            patch("fast_tracking_state.READ_RETRY_DELAYS", (0, 0)),
        ):
            reader = SnapshotReader(connect, ())
            result = await asyncio.wait_for(read_snapshot("fast-test-bot2", reader.read), timeout=2)
        await reader.close()

        self.assertEqual(result["products"]["B012345678"]["current_price"], 12)
        self.assertEqual(calls[:3], [(1, 1), (1, 9), (2, 9)])
        self.assertEqual([offset for _, offset in calls].count(1), 1)
        self.assertEqual(closed, [1, 2])

    async def test_tracking_save_keeps_a_consistent_snapshot_and_retries_same_bytes(self):
        payload = {"products": {"original": {}}}
        attempted = []
        case = self

        class Retryable(Exception):
            pass

        class Connection:
            async def execute(self, statement, parameters, *, binary):
                case.assertEqual(statement, SAVE_SNAPSHOT)
                case.assertEqual(parameters[0], "fast-test-bot1")
                attempted.append(parameters[1])
                if len(attempted) == 1:
                    payload["products"]["new"] = {}
                if len(attempted) <= 4:
                    raise Retryable()
                return SimpleNamespace(fetchone=self.fetchone)

            async def fetchone(self):
                return {"bot_id": "fast-test-bot1"}

            async def close(self):
                pass

        async def connect():
            return Connection()

        async def compress_in_test(function, *args, **kwargs):
            return function(*args, **kwargs)

        with (
            patch("fast_tracking_state.snapshot_connection", return_value=(connect, (Retryable,))),
            patch("fast_tracking_state.asyncio.sleep", new_callable=AsyncMock) as sleep,
            patch("fast_tracking_state.asyncio.to_thread", side_effect=compress_in_test),
            patch("fast_tracking_state.sys", SimpleNamespace(platform="linux")),
        ):
            size = await save_state("fast-test-bot1", payload)

        self.assertEqual(attempted, [attempted[0]] * 5)
        self.assertEqual([call.args for call in sleep.await_args_list], [(5,), (10,), (15,), (20,)])
        self.assertEqual(size, len(attempted[0]))
        self.assertEqual(json.loads(gzip.decompress(attempted[0])), {"products": {"original": {}}})

    async def test_tracking_snapshot_restarts_from_metadata_when_the_row_changes(self):
        versions = {
            "1": gzip.compress(b'{"products":{"old":{}}}'),
            "2": gzip.compress(b'{"products":{"current":{}}}'),
        }
        seen = []

        async def read(statement, parameters, label):
            if statement == SNAPSHOT_INFO:
                version = "2" if seen else "1"
                return {"size": len(versions[version]), "version": version, "row_id": "(0,1)"}
            offset, length, _, version, _ = parameters
            seen.append((version, offset))
            if version == "1" and offset > 1:
                return None
            return {"chunk": versions[version][offset - 1:offset - 1 + length]}

        with patch("fast_tracking_state.CHUNK_BYTES", 8):
            payload = await read_snapshot("fast-test-bot2", read)
        self.assertEqual(payload["products"], {"current": {}})
        self.assertEqual(seen[:3], [("1", 1), ("1", 9), ("2", 1)])

    async def test_tracking_snapshot_rejects_corrupt_gzip(self):
        packed = bytearray(gzip.compress(b'{"products":{}}'))
        packed[-8] ^= 1

        async def read(statement, parameters, label):
            if statement == SNAPSHOT_INFO:
                return {"size": len(packed), "version": "1", "row_id": "(0,1)"}
            offset, length, *_ = parameters
            return {"chunk": packed[offset - 1:offset - 1 + length]}

        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            await read_snapshot("fast-test-bot2", read)

    async def test_preflight_reads_real_chunk_and_rejects_truncation(self):
        ids = ("fast-test-bot1", "fast-test-bot2", "fast-test-bot3")
        sizes = dict(zip(ids, (32, 64, 48)))
        reads = []
        chunk = gzip.compress(b'{"products":{}}')[:8]

        async def read(statement, parameters, label):
            reads.append(parameters)
            if statement == SNAPSHOT_INFO:
                return {"size": sizes[parameters[0]], "version": "10", "row_id": "(0,1)"}
            self.assertEqual(statement, SNAPSHOT_CHUNK)
            return {"chunk": chunk}

        with patch("fast_tracking_state.CHUNK_BYTES", 8):
            await probe_snapshot_read(ids, read)
            self.assertEqual(reads, [(ids[0],), (ids[1],), (ids[2],), (1, 8, ids[1], "10", "(0,1)")])
            chunk = chunk[:-1]
            with self.assertRaisesRegex(RuntimeError, "incomplete or changed"):
                await probe_snapshot_read(ids, read)

    def test_reliable_empty_signals_in_both_languages(self):
        self.assertTrue(confirms_no_results("No results found"))
        self.assertTrue(confirms_no_results("لم يتم العثور على نتائج"))
        self.assertFalse(confirms_no_results("HTTP 503"))


if __name__ == "__main__":
    unittest.main()
