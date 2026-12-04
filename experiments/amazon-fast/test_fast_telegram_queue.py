import unittest
from types import SimpleNamespace

from fast_telegram_queue import deliver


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
        return True

    def run_queue(self, rows, replies, **kwargs):
        self.responses = iter(replies)
        return deliver(rows, self.send, self.update, now=lambda: self.clock,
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
        self.assertEqual(self.run_queue(rows, replies), 2)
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


if __name__ == "__main__":
    unittest.main()
