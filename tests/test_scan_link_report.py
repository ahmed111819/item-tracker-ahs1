import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scan_link_report import ALERT_KINDS, OFFER_KINDS, record_event, render_report, summarize


class ScanLinkReportTests(unittest.TestCase):
    def test_retries_deduplicate_pages_and_products_but_keep_actual_sends(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events = root / 'events'
            summary = root / 'actions-summary.md'
            url = 'https://www.amazon.sa/s?k=test'
            sent = dict.fromkeys(ALERT_KINDS, 0)
            found = dict.fromkeys(OFFER_KINDS, ['B012345678'])
            with patch.dict(os.environ, SCAN_REPORT_DIR=str(events),
                            GITHUB_STEP_SUMMARY=str(summary)):
                record_event('bot1', 1, url, kind='start')
                record_event('bot1', 1, url, kind='page', page=1, success=True,
                             products=['B012345678'], found=found, sent={**sent, 'coupon': 1},
                             unknown=['B012345678'])
                record_event('bot1', 1, url, kind='finish', status='failed')
                record_event('bot1', 1, url, kind='start')
                record_event('bot1', 1, url, kind='page', page=1, success=True,
                             products=['B012345678'], found=found, sent=sent, unknown=[])
                record_event('bot1', 1, url, kind='page', page=2, success=False,
                             products=[], found=dict.fromkeys(OFFER_KINDS, []), sent=sent, unknown=[])
                record_event('bot2', 1, url, kind='registered')
                render_report(events, root / 'report')
            data = json.loads((root / 'report' / 'scan-links.json').read_text(encoding='utf-8'))
            row, pending = data
            self.assertEqual((row['pages_opened'], row['pages_failed'], row['unique_products']), (1, 1, 1))
            self.assertEqual((row['found_coupon'], row['sent_coupon'], row['unrecognized_products']), (1, 1, 1))
            self.assertEqual(pending['status'], 'not_started')
            with (root / 'report' / 'scan-links.csv').open(encoding='utf-8-sig', newline='') as stream:
                self.assertEqual(next(csv.DictReader(stream))['url'], url)
            self.assertIn(f'[رابط 1](<{url}>)', summary.read_text(encoding='utf-8'))


    def test_experimental_report_preserves_the_failed_page_and_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events = root / "events"
            url = "https://www.amazon.sa/s?k=test"
            with patch.dict(os.environ, SCAN_REPORT_DIR=str(events), GITHUB_STEP_SUMMARY=""):
                record_event("fast-test-bot2", 8, url, kind="start")
                record_event("fast-test-bot2", 8, url, kind="finish", status="failed",
                             next_page=49, failure_reason="Amazon error page")
                render_report(events, root / "report")
            with (root / "report" / "scan-links.csv").open(encoding="utf-8-sig", newline="") as stream:
                row = next(csv.DictReader(stream))
            self.assertEqual((row["bot"], row["status"]), ("fast-test-bot2", "failed"))
            self.assertEqual((row["next_page"], row["failure_reason"]), ("49", "Amazon error page"))

    def test_experiment_reports_repeated_results_as_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events = root / "events"
            output = root / "report"
            url = "https://www.amazon.sa/s?i=merchant-items"
            with patch.dict(os.environ, SCAN_REPORT_DIR=str(events), GITHUB_STEP_SUMMARY=""):
                for bot in ("bot1", "fast-test-bot1", "fast-test-bot2", "fast-test-bot3"):
                    record_event(bot, 1, url, kind="start")
                    record_event(bot, 1, url, kind="finish", status="REPEATED_RESULT_PAGES", next_page=176)
                render_report(events, output)
            regular, *experimental = summarize(events)
            self.assertEqual(regular["status"], "REPEATED_RESULT_PAGES")
            self.assertTrue(all(row["status"] == "COMPLETED_REPEATED_RESULT_PAGES" for row in experimental))
            self.assertTrue(all(row["next_page"] is None for row in experimental))
            report = (output / "scan-links.md").read_text(encoding="utf-8")
            self.assertEqual(report.count("اكتمل الفحص عند تكرار النتائج"), 3)

    def test_experimental_receipts_and_card_errors_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp)
            bot = "fast-test-bot1"
            url = "https://www.amazon.sa/s?k=test"
            with patch.dict(os.environ, SCAN_REPORT_DIR=str(events)):
                record_event(bot, 1, url, kind="start")
                record_event(bot, 1, url, kind="telegram_sent", alert_kind="promotion")
                record_event(bot, 1, url, kind="page", page=1, success=True, products=[],
                             found=dict.fromkeys(OFFER_KINDS, []), sent=dict.fromkeys(ALERT_KINDS, 0),
                             unknown=[], processing_errors=2)
                record_event(bot, 1, url, kind="finish", status="PRODUCT_PROCESSING_ERRORS")
            row, = summarize(events)
            self.assertEqual((row["sent_promotion"], row["processing_errors"], row["pages_opened"]), (1, 2, 1))
            self.assertEqual(row["status"], "PRODUCT_PROCESSING_ERRORS")

    def test_experimental_summary_counts_each_link_by_final_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events = root / "events"
            output = root / "report"
            statuses = ("AMAZON_NEXT_DISABLED", "REPEATED_RESULT_PAGES", "AMAZON_ACCESS_DENIED",
                        "AMAZON_ACCESS_PAUSED", "AMAZON_SERVICE_PAUSED", "MAX_PAGES_SAFETY_CAP",
                        "PRODUCT_PROCESSING_ERRORS")
            with patch.dict(os.environ, SCAN_REPORT_DIR=str(events), GITHUB_STEP_SUMMARY=""):
                for index, status in enumerate(statuses, start=1):
                    record_event("fast-test-bot3", index, "https://www.amazon.sa/s", kind="finish", status=status)
                record_event("bot1", 1, "https://www.amazon.sa/s", kind="finish", status="AMAZON_NEXT_DISABLED")
                render_report(events, output)
            summary = (output / "scan-links.md").read_text(encoding="utf-8")
            self.assertIn("من أصل 7 رابطًا:** اكتمل 2، وتوقف 2 بسبب رفض أمازون، "
                          "وتوقف 1 بسبب HTTP 503، وبلغ 1 حد الصفحات، وبقي 1", summary)
