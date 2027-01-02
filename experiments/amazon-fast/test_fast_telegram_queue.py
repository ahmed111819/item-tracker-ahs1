import ast
import html
import json
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from promotion_digest import promotion_hint, queue_new_pages, Promotion, campaign_notice_text, campaign_quantity_alerts, queue_campaign_quantities
from fast_telegram_queue import suppress_legacy_quantity_notices, telegram_request
from fast_product_alerts import select_individual_offer, product_candidate, additional_offer_details, ProductAlertBuffer
from deal_offer_rules import classify_offers, offer_payable_details, reviewed_promotion_details
from fast_telegram_queue import deliver, enqueue, recover_stale_deliveries, telegram_payload, update_delivery


def response(status, **payload):
    return SimpleNamespace(ok=status < 400, status_code=status, json=lambda: payload)


def message(key, priority, *, photo=False, retry_at=0):
    return {
        "alert_key": key,
        "details": {
            "priority": priority, "text": key, "image_url": "photo" if photo else None,
            "retry_at": retry_at,
        },
    }


class ProductOfferTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_message_with_price_coupon_and_checkout(self):
        deals = classify_offers(100, 250, "40% off coupon applied You pay SAR 60 with coupon; Get 15% off on checkout")
        candidate = product_candidate("B000000001", "A & B", 100, deals, None, {}, {}, (30, 30, 50))
        send = Mock(return_value=True)
        async with ProductAlertBuffer(send, Mock(), inspect=None, coalesce_seconds=0) as worker:
            worker.submit(candidate)
            worker.submit(candidate)
        send.assert_called_once()
        offer = send.call_args.args[4]
        self.assertEqual(len(offer["keys"]), 2)
        for bot in (1, 2, 3):
            with self.subTest(bot=bot):
                path = Path(__file__).with_name(f"scanner_amazon_sa_bot{bot}.py")
                tree = ast.parse(path.read_text(encoding="utf-8"))
                builder = next(node for node in tree.body
                               if isinstance(node, ast.FunctionDef) and node.name == "build_telegram_caption")
                namespace = dict(html=html, offer_payable_details=offer_payable_details,
                                 reviewed_promotion_details=reviewed_promotion_details,
                                 additional_offer_details=additional_offer_details)
                exec(compile(ast.Module(body=[builder], type_ignores=[]), str(path), "exec"), namespace)
                render = namespace["build_telegram_caption"]
                caption = render(candidate.title, candidate.asin, 100, offer)
                self.assertTrue(caption.startswith("🎉 <b>خصم جديد 60.00%</b>\n📝"))
                self.assertIn("A &amp; B", caption)
                self.assertIn("السعر الحالي: 100.00 SAR", caption)
                self.assertIn("السعر بعد الكوبون: 60.00 SAR", caption)
                self.assertIn("85.00 SAR", caption)
                self.assertIn("250.00 SAR", caption)
                self.assertEqual(caption.count("رابط المنتج"), 1)
                self.assertNotIn("كل خصم", caption)
                coupon = next(item for item in offer["visible"] if "coupon" in item["type"])
                caption = render(candidate.title, candidate.asin, 100, {**coupon, "visible": offer["visible"]})
                self.assertTrue(caption.startswith("🎟️ <b>كوبون جديد 40.00%</b>\n📝"))
                self.assertEqual(caption.count("40.00%"), 1)
                self.assertIn("السعر السابق المعروض: 250.00 SAR", caption)

    async def test_new_coupon_with_old_price_drop(self):
        deals = classify_offers(100, 250, "Save 35% with coupon; Save 5% at checkout")
        candidate = product_candidate("B000000001", "Title", 100, deals, None, {}, {}, (30, 30, 50))
        send = Mock(return_value=True)
        def inspect(items):
            return {item.key: {"blocked": False, "duplicate": item.kind == "price_drop_80"} for item in items}
        async with ProductAlertBuffer(send, Mock(), inspect=inspect, coalesce_seconds=0) as worker:
            worker.submit(candidate)
        send.assert_called_once()
        self.assertIn("|coupon|", send.call_args.args[0])
        self.assertEqual(len(send.call_args.args[4]["visible"]), 2)
        self.assertIsNone(product_candidate("B000000001", "Title", 100,
                           classify_offers(100, None, "Save 12% on 1 when you buy 2"),
                           None, {}, {}, (30, 30, 50)))

    def test_overlap_identity_survives_reordering_and_matches_new_offer(self):
        from promotion_digest import overlap_blocks
        product = {"B000000001": ("Title", 100)}
        offers = {code: Promotion("https://www.amazon.sa/promotion/psp/" + code, title, product, True)
                  for code, title in (("TESTCODE1", "Save 15%"), ("TESTCODE2", "Save 20%"))}
        first, second = {}, {}
        overlap_blocks(offers, identities=first)
        overlap_blocks(dict(reversed(list(offers.items()))), identities=second)
        self.assertEqual(set(first), set(second))
        self.assertEqual(len(first), 2)
        offers["TESTCODE2"].title = "Save 25%"
        second.clear()
        overlap_blocks(offers, identities=second)
        self.assertEqual(len(set(second) - set(first)), 1)


class PageDigestTests(unittest.TestCase):
    def test_list_failed_link_once_even_after_recovery(self):
        a, b = "AVECBGFYHYQGV", "A1P301ADJZ8M0D"
        offers = {code: Promotion("https://www.amazon.sa/promotion/psp/" + code, "Save 20%")
                  for code in (a, b)}
        seen, messages = set(), []

        def enqueue_once(codes, render):
            fresh = codes - seen
            if fresh:
                messages.extend(render(fresh))
                seen.update(fresh)
            return fresh

        with patch("fast_telegram_queue.enqueue_page_digest", side_effect=enqueue_once):
            offers[a].title = ""
            self.assertEqual(queue_new_pages(offers, {a}, "1", True), {a})
            self.assertFalse(queue_new_pages(offers, {a}, "1b", False))
            self.assertFalse(offers[a].complete)
            self.assertEqual(offers[a].title, "")
            offers[a].title = "Save 20%"
            offers[a].complete = True
            self.assertFalse(queue_new_pages(offers, {a}, "2", False))
            offers[b].complete = True
            self.assertEqual(queue_new_pages(offers, {a, b}, "3", False), {b})
            self.assertFalse(queue_new_pages(offers, {b, a}, "4", False))
        self.assertEqual(len(messages), 2)
        self.assertIn(a, messages[0])
        self.assertNotIn(a, messages[1])
        self.assertIn(b, messages[1])
        self.assertIn("تعذر", messages[0])
        self.assertEqual(messages[0].count(offers[a].url), 1)
        self.assertNotIn("تعذر", messages[1])

    def test_failed_pages_hide_partial_claims_and_exclude_known_five_percent(self):
        code = "AVECBGFYHYQGV"
        page = Promotion("https://www.amazon.sa/promotion/psp/" + code, "", {"B000000001": ("X", 30)})
        messages = []

        def capture(codes, render):
            if codes:
                messages.extend(render(codes))
            return codes

        with patch("fast_telegram_queue.enqueue_page_digest", side_effect=capture):
            for title in ("Save 5% on groceries", "خصم ٥٪", "Buy 2, save 10% on 1",
                          "Save 8.75% at checkout", "خصم ٩٪", "Buy 2, save 18% on 1"):
                page.title = title
                self.assertFalse(queue_new_pages({code: page}, {code}, "1", False))
            page.title = "Buy 3, Save SAR 27.00"
            page.products = {"B000000002": ("Y", 100)}
            self.assertFalse(queue_new_pages({code: page}, {code}, "1", False))
            page.products["B000000001"] = ("X", 90)
            self.assertEqual(queue_new_pages({code: page}, {code}, "2", False), {code})
            page.url = "https://example.org/promotion/psp/" + code
            self.assertFalse(queue_new_pages({code: page}, {code}, "3", False))
        self.assertEqual(len(messages), 1)
        self.assertNotIn("SAR 27", messages[0])
        self.assertIn("تعذر", messages[0])

    def test_readable_seller_and_conditional_titles_survive_classification(self):
        code = "A1H8DWUHCUOPBC"
        page = Promotion("https://www.amazon.sa/promotion/psp/" + code,
                         "10% off SAR 3.00 Purchase from this seller", complete=True)
        messages = []
        def capture(codes, render):
            messages.extend(render(codes))
            return codes

        with patch("fast_telegram_queue.enqueue_page_digest", side_effect=capture):
            queue_new_pages({code: page}, {code}, "1", False)
            self.assertIn("خصم 10% على مشتريات بقيمة 3.00 ريال من هذا البائع", messages[0])
            self.assertNotIn("تعذر", messages[0])
            page.title = "Extra 15% off up to SAR 50.00 | Code:NEW15"
            queue_new_pages({code: page}, {code}, "2", False)
            self.assertIn("Code:NEW15", messages[1])
            self.assertNotIn("تعذر", messages[1])
            page.complete = False
            page.banner_read = True
            page.title = "Buy 2 Get 10%, Buy 3 Get 15%, Buy 5 Get 20%"
            queue_new_pages({code: page}, {code}, "3", False)
            self.assertIn("Buy 5 Get 20%", messages[2])
            self.assertIn("تعذر استكمال قراءة منتجات", messages[2])
            self.assertNotIn("تعذر قراءة التفاصيل", messages[2])

    def test_quantity_or_five_percent_cannot_fall_back_to_the_page_list(self):
        code = "A3B5D52TPMUQFP"
        page = Promotion("https://www.amazon.sa/promotion/psp/" + code, "", {"B000000001": ("X", 30)}, True)
        with patch("fast_telegram_queue.enqueue_page_digest", return_value=set()) as put:
            for title in ("Save 9% on selected groceries", "Save 8.5%", "خصم ٧٪", "Save 5% on selected groceries", "Buy 2, save 5% on 1", "خصم ٥٪",
                          "Buy 2, save 10% on 1", "Buy 3, Save SAR 27.00", "Save 9.99%"):
                page.title = title
                queue_new_pages({code: page}, {code}, "1", False)
                self.assertEqual(put.call_args.args[0], set(), title)

            page.products.clear()
            for title in ("Buy 3, Save SAR 27.00", "", "Save 10%", "وفر ١٠٪", "Save 5% or 20%"):
                page.title = title
                queue_new_pages({code: page}, {code}, "2", False)
                self.assertEqual(put.call_args.args[0], {code}, title)

    def test_duplicate_claims_and_batch_insert_use_one_transaction(self):
        from fast_telegram_queue import enqueue_page_digest
        connection = Mock()
        connection.execute.return_value.fetchone.side_effect = [None, {"alert_key": "new"}]
        with patch("postgres_storage._connect", return_value=nullcontext(connection)), \
                patch("fast_telegram_queue.enqueue", return_value=True) as put:
            render = Mock(return_value=["one", "two"])
            self.assertEqual(enqueue_page_digest({"A1", "A2"}, render), {"A2"})
            render.assert_called_once_with({"A2"})
            self.assertEqual(put.call_count, 2)
            for call in put.call_args_list:
                self.assertIs(call.kwargs["transaction"], connection)
            query, params = connection.execute.call_args.args
            self.assertIn("ON CONFLICT (alert_key) DO NOTHING", query)
            self.assertEqual(params[0], "fast-test|digest|quantity|A2")
            self.assertEqual(json.loads(params[-1])["delivery"], "grouped")


class QuantityNoticeTests(unittest.TestCase):
    def test_one_campaign_key_across_scans_and_products(self):
        code = "A3B5D52TPMUQFP"
        products = {f"B{i:09d}": (f"Bath & care {i}", 31 + i) for i in range(13)}
        products["B08CFWR2CC"] = ("Regular alert", 26.94)
        campaign = Promotion("https://www.amazon.sa/promotion/psp/" + code,
                             "Buy 3, Save SAR 27.00.", products, complete=True)
        connection = Mock()
        connection.execute.return_value.fetchall.return_value = [{"asin": "B000000000"}]
        storage = SimpleNamespace(_connect=lambda: nullcontext(connection))
        delivered = {}
        def enqueue_once(key, **details):
            if key in delivered:
                return False
            delivered[key] = details
            return True

        with patch.dict(sys.modules, {"postgres_storage": storage}), \
                patch("fast_telegram_queue.enqueue", side_effect=enqueue_once):
            for _ in range(2):
                self.assertEqual(queue_campaign_quantities({code: campaign}, set(products)), {code})
                products["B000000001"] = ("Changed price", 32.5)
        self.assertEqual(len(delivered), 1)
        message = delivered["digest|quantity|" + code]["text"]
        self.assertEqual(message.count("/dp/"), 10)
        self.assertIn("شيّك البانر للباقي", message)
        self.assertIn("Bath &amp; care 1", message)
        self.assertNotIn("B000000000", message)
        self.assertNotIn("B000000012", message)
        self.assertIn("B08CFWR2CC", message)
        self.assertIn("33.41%", message)
        self.assertLess(len(message), 4096)

    def test_ten_percent_minimum_on_actual_basket_and_keep_higher_tiers(self):
        code = "A3B5D52TPMUQFP"
        products = {"B000000001": ("A", 100), "B000000002": ("B", 90)}
        page = Promotion("https://www.amazon.sa/promotion/psp/" + code, "", products, True)
        for title in ("Buy 2, save 9%", "Buy 2, save 9.99%", "وفر ٨٪ على أي من ٢ أو أكثر", "Save 6.5% on any 2 or more"):
            self.assertFalse(promotion_hint(title))
            page.title = title
            self.assertFalse(list(campaign_quantity_alerts({code: page}, set(products))))
        page.title = "Buy 2, save 18% on 1."
        self.assertFalse(list(campaign_quantity_alerts({code: page}, set(products))))
        page.title = "Buy 3, Save SAR 27.00."
        [(_, notices)] = campaign_quantity_alerts({code: page}, set(products))
        self.assertEqual(set(notices), {"B000000002"})
        for title in ("Buy 2, save 10%", "Buy 2 Get 8%, Buy 3 Get 15% Off on Toys"):
            page.title = title
            self.assertTrue(promotion_hint(title))
            [(_, notices)] = campaign_quantity_alerts({code: page}, set(products))
            self.assertTrue(all(item.offer["discount_percent"] > 9 for item in notices.values()))

    def test_exclude_five_percent_and_unverified_products(self):
        code = "A3B5D52TPMUQFP"
        asin = "B07T4JJZYN"
        campaign = Promotion("https://www.amazon.sa/promotion/psp/A3B5D52TPMUQFP",
                             "", {asin: ("Bath", 30.46)}, complete=True)
        for title in ("Buy 2, save 5%", "Save 5% on any 2 or more", "وفر ٥٪ على أي من ٢ أو أكثر",
                      "Buy 2 get a free gift", "Buy 2, Save SAR 15 with bank card"):
            campaign.title = title
            with self.subTest(title=title):
                self.assertFalse(list(campaign_quantity_alerts({code: campaign}, {asin})))
        campaign.title = "Buy 3, Save SAR 27.00."
        _, notices = next(campaign_quantity_alerts({code: campaign}, {asin}))
        self.assertEqual(notices[asin].offer["discount_percent"], 29.55)
        self.assertNotIn("البانر", campaign_notice_text(campaign, notices.values()))
        self.assertFalse(list(campaign_quantity_alerts({code: campaign}, set())))
        campaign.complete = False
        self.assertFalse(list(campaign_quantity_alerts({code: campaign}, {asin})))


    def test_quantity_offers_above_threshold_never_fan_out(self):
        for text in ("Buy any 2, Get 1 free", "Get 3 for 2", "Buy 3, Save SAR 27.00"):
            self.assertIsNone(select_individual_offer(classify_offers(26.94, None, text), 30, 30))
        deals = classify_offers(26.94, None, "Buy 1 get 1 free; Save 40% with coupon")
        self.assertEqual(select_individual_offer(deals, 30, 30)["type"], "percent_coupon")

    def test_campaign_photo_multipart_and_text_fallback(self):
        details = dict(text="Offer", keyboard=None, image_url=bytes.fromhex("ffd8ffd9"))
        request = telegram_request(details, "chat", "123", True)
        self.assertEqual(request["files"]["photo"][1], bytes.fromhex("ffd8ffd9"))
        self.assertEqual(request["data"]["caption"], "Offer")
        self.assertNotIn("photo", request["data"])
        self.assertEqual(telegram_request(details, "chat", None, False)["json"]["text"], "Offer")


class TelegramQueueTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.requests = []
        self.updates = []

    def sleep(self, seconds):
        self.clock += seconds

    def send(self, details, photo):
        self.requests.append((details["text"], self.clock, photo))
        return next(self.responses)

    def update(self, key, state, **details):
        self.updates.append((key, state, details))
        current = self.pending[key]["details"]
        current.update(details, delivery=state)
        return True

    def read_pending(self):
        return [row for row in self.pending.values()
                if row["details"].get("delivery", "pending") == "pending"]

    def run_queue(self, rows, replies, *, read_pending=None, **kwargs):
        self.pending = {row["alert_key"]: deepcopy(row) for row in rows}
        self.responses = iter(replies)
        return deliver(read_pending or self.read_pending, self.send, self.update, now=lambda: self.clock,
                       sleep=self.sleep, **kwargs)

    def test_highest_discount_first_with_stable_ties_and_paced_digest(self):
        rows = [message("low", 40), message("first", 90), message("second", 90),
                message("digest", -1)]
        count = self.run_queue(rows, [response(200, ok=True)] * 4)
        self.assertEqual(count, 4)
        self.assertEqual([call[:2] for call in self.requests],
                         [("first", 0), ("second", 5), ("low", 10), ("digest", 15)])

    def test_respects_retry_after_before_delivering_the_next_item(self):
        rows = [message("low", 40), message("high", 80)]
        replies = [response(429, error_code=429, parameters={"retry_after": 22}),
                   response(200, ok=True), response(200, ok=True)]
        with patch("builtins.print") as log:
            self.assertEqual(self.run_queue(rows, replies), 2)
        warning = log.call_args_list[0].args[0]
        self.assertIn("Telegram HTTP 429", warning)
        self.assertIn("sendMessage limited at 1970-01-01T00:00:00+00:00", warning)
        self.assertIn("retry_after=22s; waiting 22s until 1970-01-01T00:00:22+00:00", warning)
        self.assertEqual([call[:2] for call in self.requests],
                         [("high", 0), ("high", 22), ("low", 27)])
        self.assertIn(("high", "pending", {"retry_at": 22}), self.updates)

    def test_long_cooldown_does_not_send_lower_priority_messages(self):
        rows = [message("low", 40), message("high", 80)]
        self.assertEqual(self.run_queue(rows, [response(
            429, parameters={"retry_after": 700}
        )]), 0)
        self.assertEqual(len(self.requests), 1)
        self.assertIn(("high", "pending", {"retry_at": 700}), self.updates)
        resumed = [message("low", 95), message("high", 80, retry_at=700)]
        self.requests.clear()
        self.assertEqual(self.run_queue(resumed, [], seconds=600), 0)
        self.assertFalse(self.requests)

    def test_bad_photo_falls_back_to_text_at_the_same_pace(self):
        count = self.run_queue([message("high", 80, photo=True)],
                               [response(400), response(200, ok=True)])
        self.assertEqual(count, 1)
        self.assertEqual(self.requests, [("high", 0, True), ("high", 5, False)])

    def test_invalid_destination_preserves_queue(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            self.run_queue([message("high", 80)], [response(403)])
        self.assertIn(("high", "pending", {}), self.updates)

    def test_missing_rate_limit_duration_uses_logged_fallback(self):
        replies = [response(429, parameters=None), response(200, ok=True)]
        with patch("builtins.print") as log:
            self.assertEqual(self.run_queue([message("high", 80, photo=True)], replies), 1)
        self.assertIn("sendPhoto", log.call_args_list[0].args[0])
        self.assertIn("retry_after missing or invalid; waiting 5s", log.call_args_list[0].args[0])
        self.assertEqual([request[1] for request in self.requests], [0, 5])

    def test_rate_limited_alert_stays_pending_after_four_retries(self):
        rows = [message("high", 80), message("low", 40)]
        replies = [response(429, parameters={"retry_after": 70})] * 5
        replies.append(response(200, ok=True))
        self.assertEqual(self.run_queue(rows, replies), 1)
        self.assertEqual([call[:2] for call in self.requests],
                         [("high", 0), ("high", 70), ("high", 140), ("high", 210), ("high", 280), ("low", 350)])
        self.assertEqual(self.pending["high"]["details"]["delivery"], "pending")
        self.assertEqual(self.pending["high"]["details"]["retry_at"], 350)

    def test_queued_label_removed_for_photos_and_text(self):
        details = {"text": "<b>بوت التجربة</b>\n\nOffer", "image_url": "photo", "keyboard": None}
        self.assertEqual(telegram_payload(details, "chat", None, True)["caption"], "Offer")
        self.assertEqual(telegram_payload(details, "chat", None, False)["text"], "Offer")

    def test_uncertain_telegram_response_fails_sender_and_preserves_delivery(self):
        with self.assertRaisesRegex(RuntimeError, "uncertain.*HTTP 502"):
            self.run_queue([message("high", 80)], [response(502)])
        self.assertIn(("high", "uncertain", {"reason": "telegram_502"}), self.updates)

    def test_counts_confirmed_delivery_against_its_search(self):
        row = message("high", 80, photo=True)
        row["details"]["source"] = {
            "bot": "fast-test-bot3", "index": 2, "url": "https://www.amazon.sa/s?k=test",
            "alert_kind": "price_drop", "run_id": "10", "run_attempt": "1",
        }
        report = SimpleNamespace(record_event=Mock())
        with (
            patch.dict(sys.modules, {"scan_link_report": report}),
            patch.dict("os.environ", {"GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}),
        ):
            self.assertEqual(self.run_queue([row], [response(400), response(200, ok=True)]), 1)
        report.record_event.assert_called_once_with(
            "fast-test-bot3", 2, "https://www.amazon.sa/s?k=test", kind="telegram_sent", alert_kind="price_drop",
        )

    def test_linked_notice_waits_for_campaigns_but_other_products_send_immediately(self):
        linked = message("linked", 90)
        linked["details"]["source"] = {"wait_for_promotions": True, "run_id": "123", "run_attempt": "1"}
        with patch.dict("os.environ", {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1"}), \
                patch("fast_telegram_queue.record_confirmed_delivery"):
            count = self.run_queue([linked, message("normal", 40)], [response(200, ok=True)] * 2,
                                   scan_done=lambda: self.clock >= 10)
        self.assertEqual(count, 2)
        self.assertEqual([call[:2] for call in self.requests], [("normal", 0), ("linked", 11)])

    def test_live_sender_waits_for_products_and_rechecks_priority_before_each_send(self):
        arrivals = [(2, message("first", 42)), (5, message("medium", 50)),
                    (7, message("high", 95)), (20, message("digest", -1))]

        def read_pending():
            while arrivals and arrivals[0][0] <= self.clock:
                _, row = arrivals.pop(0)
                self.pending[row["alert_key"]] = row
            return self.read_pending()

        count = self.run_queue([], [response(200, ok=True)] * 4, read_pending=read_pending,
                               scan_done=lambda: self.clock >= 20)
        self.assertEqual(count, 4)
        self.assertEqual([call[:2] for call in self.requests],
                         [("first", 3), ("high", 8), ("medium", 13), ("digest", 21)])


class SharedRegistryTests(unittest.TestCase):
    alert = "B000000001|coupon|example"
    queued = "fast-test|" + alert

    def connect(self, *answers):
        connection = Mock()
        connection.execute.side_effect = [
            SimpleNamespace(fetchone=lambda row=row: row) for row in answers
        ]
        storage = SimpleNamespace(_connect=lambda: nullcontext(connection))
        return connection, patch.dict(sys.modules, {"postgres_storage": storage})

    def test_enqueue_checks_the_original_key_and_skips_sent_alerts(self):
        connection, storage = self.connect(None)
        with storage:
            self.assertFalse(enqueue(self.alert, priority=70, text="Test"))
        query, parameters = connection.execute.call_args.args
        self.assertIn("status = 'sent'", query)
        self.assertEqual((parameters[0], parameters[-1]), (self.queued, self.alert))

    def test_sent_original_alert_is_suppressed_before_telegram(self):
        pending = {"details": {"delivery": "pending", "priority": 70, "image_url": None}}
        connection, storage = self.connect(pending, {"reserved": False}, {"sent": True}, None)
        send = Mock()
        with storage:
            count = deliver(lambda: [{"alert_key": self.queued, **pending}], send, update_delivery)
        self.assertEqual(count, 0)
        send.assert_not_called()
        self.assertEqual(json.loads(connection.execute.call_args.args[1][2]), {
            "reason": "shared_alert_already_sent", "delivery": "suppressed",
        })

    def test_original_reservation_in_progress_leaves_test_alert_pending(self):
        pending = {"details": {"delivery": "pending"}}
        connection, storage = self.connect(pending, {"reserved": False}, None)
        with storage:
            self.assertFalse(update_delivery(self.queued, "sending"))
        self.assertEqual(connection.execute.call_count, 3)
        self.assertIn("reserve_alert", connection.execute.call_args_list[1].args[0])

    def test_success_marks_the_same_shared_key_sent(self):
        pending = {"details": {"delivery": "pending"}}
        connection, storage = self.connect(pending, {"reserved": True}, None)
        with storage:
            self.assertTrue(update_delivery(self.queued, "sending"))
        claim_args = connection.execute.call_args_list[1].args[1]
        self.assertEqual(claim_args[0], self.alert)
        sending = {"details": json.loads(connection.execute.call_args.args[1][2])}
        self.assertEqual(sending["details"]["shared_reservation"], claim_args[2])

        connection, storage = self.connect(sending, {"finished": True}, None)
        with storage:
            self.assertTrue(update_delivery(self.queued, "sent", message_id=123))
        finish_query, finish_args = connection.execute.call_args_list[1].args
        self.assertIn("finish_alert", finish_query)
        self.assertEqual(finish_args, (self.alert, claim_args[1], claim_args[2], True))
        self.assertEqual(json.loads(connection.execute.call_args.args[1][2]),
                         {"message_id": 123, "delivery": "sent"})

    def test_retry_releases_shared_claim_but_keeps_the_test_queue_entry(self):
        sending = {"details": {"delivery": "sending", "shared_reservation": "lease", "text": "test"}}
        connection, storage = self.connect(sending, {"finished": True}, None)
        with storage:
            self.assertTrue(update_delivery(self.queued, "pending", retry_at=22))
        self.assertFalse(connection.execute.call_args_list[1].args[1][-1])
        self.assertEqual(json.loads(connection.execute.call_args.args[1][2]),
                         {"text": "test", "retry_at": 22, "delivery": "pending"})

    def test_product_blocked_after_enqueue_is_suppressed_before_sending(self):
        pending = {"details": {"delivery": "pending", "priority": 70, "image_url": None},
                   "product_blocked": True}
        connection, storage = self.connect(pending, None)
        send = Mock()
        with storage:
            count = deliver(lambda: [{"alert_key": self.queued, **pending}], send, update_delivery)
        self.assertEqual(count, 0)
        send.assert_not_called()
        self.assertIn("public.product_blocks", connection.execute.call_args_list[0].args[0])
        self.assertEqual(connection.execute.call_args_list[0].args[1], ("B000000001", self.queued))
        self.assertEqual(json.loads(connection.execute.call_args.args[1][2]), {
            "reason": "product_blocked", "delivery": "suppressed",
        })

    def test_digest_does_not_reserve_a_product_alert_key(self):
        connection, storage = self.connect({"details": {"delivery": "pending"}}, None)
        with storage:
            self.assertTrue(update_delivery("fast-test|digest|1|2", "sending"))
        self.assertEqual(connection.execute.call_count, 2)

    def test_retire_only_pending_individual_notices(self):
        connection, storage = self.connect()
        connection.execute.side_effect = None
        connection.execute.return_value.rowcount = 4
        with storage:
            self.assertEqual(suppress_legacy_quantity_notices(), 4)
        query, values = connection.execute.call_args.args
        self.assertIn("split_part(alert_key, '|', 3) = 'quantity_notice'", query)
        self.assertIn("details->>'delivery' = 'pending'", query)
        self.assertEqual(values, ("fast-test|%",))

    def test_stale_sends_are_quarantined_without_requeueing(self):
        connection, storage = self.connect()
        connection.execute.side_effect = None
        connection.execute.return_value.rowcount = 2
        with storage, patch("builtins.print"):
            self.assertEqual(recover_stale_deliveries(), 2)
        query, values = connection.execute.call_args.args
        self.assertIn("'sending'", query)
        self.assertIn('"delivery":"uncertain"', query)
        self.assertEqual(values, ("fast-test|%", 1800))


if __name__ == "__main__":
    unittest.main()
