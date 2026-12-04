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
