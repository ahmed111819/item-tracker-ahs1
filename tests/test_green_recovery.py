import os
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import green_promotion_tracker as bot
import green_supervisor as supervisor


class RecoveryTests(unittest.TestCase):
    def test_rest_extends_deadline_and_polling_is_not_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "deadline"
            with patch.dict(os.environ, GREEN_DEALS_DEADLINE=str(path)), patch.object(
                bot.time, "monotonic", return_value=10
            ) as clock:
                guard = bot.ScanWatchdog()
                guard.set_phase("rest", expected_wait=300)
                self.assertEqual(float(path.read_text()), 310 + bot.SCAN_STALL_SECONDS)
                guard.observe_details(9, 1)
                clock.return_value = 20
                guard.observe_details(9, 0)
                self.assertEqual(float(path.read_text()), 10 + bot.SCAN_STALL_SECONDS)
                guard.observe_details(8, 0)
                self.assertEqual(float(path.read_text()), 20 + bot.SCAN_STALL_SECONDS)

    def test_stalled_process_stopped(self):
        child = Mock(pid=1234)
        child.wait.side_effect = [subprocess.TimeoutExpired("tracker", 5), 0, 0]
        deadline = Mock()
        deadline.read_text.return_value = "-1000"
        with patch.object(supervisor.os, "killpg", create=True) as kill, patch.object(
            supervisor.signal, "SIGKILL", 9, create=True
        ):
            self.assertEqual(supervisor.monitor(child, deadline), 75)
            kill.assert_any_call(child.pid, supervisor.signal.SIGTERM)

    def test_only_watchdog_exit_restarts_and_restarts_are_bounded(self):
        for codes, expected in [([-15], -15), ([0], 0), ([1], 1), ([75, 0], 0), ([75]*3, 75)]:
            with patch.object(supervisor.subprocess, "Popen") as start, patch.object(
                supervisor, "monitor", side_effect=codes
            ), patch.object(supervisor.time, "sleep"):
                self.assertEqual(supervisor.supervise(["--continuous"]), expected)
                self.assertEqual(start.call_count, len(codes))

    def test_cache_survives_reconnect_not_new_round_or_different_seller(self):
        cycle = bot.DetailRound()
        read = Mock(return_value=(["offer"], None, 0))
        for stamp, seller, reused in [(1,"a",False), (1,"a",True), (1,"b",False), (2,"a",False)]:
            cycle.start(stamp, stamp)
            self.assertEqual(cycle.read_product(stamp, seller, read)[1], reused)
        self.assertEqual(read.call_count, 3)

    def test_failed_read_preserves_comparison_but_never_prices_cached_offer(self):
        conn = MagicMock()
        price = Decimal("10")
        asin = "B0054RYRLC"
        url = "https://www.amazon.sa/dp/" + asin
        pending = "🆕 منتج جديد\n\n🏷️ Water"
        old = {"old": {"label": "Save 15% when you spend SAR 100", "code": ""}}
        conn.execute.return_value.fetchone.return_value = (
            "Water", price, url, "", pending, url, "", 1, None, old, "", None, price, True, True
        )
        with patch.object(bot, "available_offer_deliveries", return_value={"__product__"}), \
             patch.object(bot, "reserve_offer_deliveries"):
            _, alert = bot.record_product_detail(conn, (1, asin, url, price, None, 3), None)
        self.assertNotIn("15%", alert[0])
        self.assertIn("6.00", alert[0])
        self.assertFalse(conn.execute.call_args.args[1][0])

    def test_delivery_rechecks_price_and_unverified_green(self):
        conn = MagicMock()
        claim = (1, "B0054RYRLC", 1, None, ["old", "url", "", "10", "Save 15% when you spend SAR 100"], 0)
        with patch.object(bot, "available_offer_deliveries", return_value=set()):
            for price in [10, 11]:
                conn.execute.return_value.fetchone.return_value = (
                    ["__green__"], bot.NEW_OFFER_ALERT, {}, 0, "", "", Decimal(price)
                )
                self.assertIsNone(bot.prepare_alert_delivery(conn, claim))

    def test_quiet_price_threshold(self):
        for price, expected in [(95, False), (94, True), (101, False)]:
            self.assertEqual(bot.is_notifiable_price_drop(100, price), expected)
