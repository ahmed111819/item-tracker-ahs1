"""Verify the Telegram block path without making Telegram or database requests."""

import ast
import importlib.util
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


class TelegramCallbackTests(unittest.TestCase):
    def setUp(self):
        source = ROOT / "telegram_callbacks.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        database_import = next(node for node in tree.body
                               if isinstance(node, ast.ImportFrom) and node.module == "postgres_storage")
        database = SimpleNamespace(**{alias.name: Mock() for alias in database_import.names})
        self.edit = Mock(return_value=True)
        mocks = {
            "requests": SimpleNamespace(Session=Mock()),
            "postgres_storage": database,
            "telegram_product_buttons": SimpleNamespace(edit_product_keyboard=self.edit),
        }
        spec = importlib.util.spec_from_file_location("callbacks_under_test", source)
        self.callbacks = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, mocks):
            spec.loader.exec_module(self.callbacks)
        self.callbacks.TOKEN = "test-token"
        self.callbacks.CHAT_ID = "-100123"

    def test_block_button_writes_block_updates_keyboard_then_commits_offset(self):
        callbacks = self.callbacks
        item = {
            "id": "click",
            "data": "pb:block:B012345678:99.50",
            "from": {"id": 42},
            "message": {"chat": {"id": -100123}, "message_id": 900},
        }
        callbacks.get_telegram_update_offset.return_value = 123
        callbacks.telegram_call = Mock(side_effect=[
            {"result": [{"update_id": 125, "callback_query": item}]}, {"ok": True},
        ])
        callbacks.create_or_get_product_block.return_value = {"status": "active", "blocked_price": 99.50}
        calls = Mock()
        calls.attach_mock(callbacks.create_or_get_product_block, "create")
        calls.attach_mock(self.edit, "edit")
        calls.attach_mock(callbacks.save_telegram_update_offset, "offset")
        callbacks.poll_callbacks(5)

        self.assertEqual([entry[0] for entry in calls.mock_calls], ["create", "edit", "offset"])
        callbacks.create_or_get_product_block.assert_called_once_with(
            asin="B012345678", blocked_price=99.50, updated_by="42",
            message_chat_id="-100123", message_id=900,
        )
        self.edit.assert_called_once_with("test-token", "-100123", 900, "B012345678", "blocked", 99.50)
        callbacks.save_telegram_update_offset.assert_called_once_with(126)

    def test_standby_listener_does_not_poll_until_it_acquires_the_shared_lock(self):
        callbacks = self.callbacks
        slots = iter((False, True))
        unlocks = []

        @contextmanager
        def poll_slot():
            acquired = next(slots)
            try:
                yield acquired
            finally:
                unlocks.append(acquired)

        def poll(seconds):
            self.assertEqual(seconds, 5)
            self.assertEqual(unlocks, [False])
            callbacks.STOP = True

        with patch.object(callbacks, "callback_polling_slot", poll_slot), \
             patch.object(callbacks, "poll_callbacks", side_effect=poll) as poller, \
             patch.object(callbacks.signal, "signal"), patch.object(callbacks.time, "sleep"), \
             patch.object(sys, "argv", ["telegram_callbacks.py", "--poll-seconds", "5"]):
            callbacks.main()
        poller.assert_called_once_with(5)
        self.assertEqual(unlocks, [False, True])


class TelegramKeyboardTests(unittest.TestCase):
    def setUp(self):
        driver = SimpleNamespace(
            Session=Mock(), Timeout=type("Timeout", (Exception,), {}),
            ConnectionError=type("ConnectionError", (Exception,), {}),
            RequestException=type("RequestException", (Exception,), {}),
        )
        spec = importlib.util.spec_from_file_location("keyboard_under_test", ROOT / "telegram_product_buttons.py")
        self.keyboard = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"requests": driver}):
            spec.loader.exec_module(self.keyboard)

    @staticmethod
    def response(status, **result):
        return SimpleNamespace(status_code=status, ok=status == 200, json=lambda: result)

    def test_keyboard_already_in_requested_state_counts_as_success(self):
        post = self.keyboard._HTTP.post
        post.return_value = self.response(400, description="Bad Request: message is not modified")
        self.assertTrue(self.keyboard.edit_product_keyboard("test-token", "-100123", 900, "B012345678", "blocked"))
        post.assert_called_once()

    def test_keyboard_retries_transient_errors_and_honors_telegram_delay(self):
        post = self.keyboard._HTTP.post
        post.side_effect = [
            self.response(502), self.response(429, parameters={"retry_after": 2}), self.response(200, ok=True),
        ]
        with patch.object(self.keyboard.time, "sleep") as sleep:
            self.assertTrue(self.keyboard.edit_product_keyboard("test-token", "-100123", 900, "B012345678", "blocked"))
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        self.assertEqual(post.call_count, 3)

    def test_missing_telegram_message_is_a_permanent_error(self):
        post = self.keyboard._HTTP.post
        post.return_value = self.response(400, description="Bad Request: message to edit not found")
        with patch.object(self.keyboard.time, "sleep") as sleep:
            self.assertFalse(self.keyboard.edit_product_keyboard("test-token", "-100123", 900, "B012345678", "blocked"))
        post.assert_called_once()
        sleep.assert_not_called()
