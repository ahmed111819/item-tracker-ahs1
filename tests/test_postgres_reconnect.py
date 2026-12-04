"""Connection failures may retry before SQL, while transactions execute once."""

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch


class ConnectionErrorForTest(Exception):
    sqlstate = None


class PostgresReconnectTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"GITHUB_ACTIONS": "false", "POSTGRES_REUSE_CONNECTIONS": "false"}))
        driver = types.ModuleType("psycopg")
        driver.Error = ConnectionErrorForTest
        driver.OperationalError = ConnectionErrorForTest
        driver.connect = MagicMock()
        rows = types.ModuleType("psycopg.rows")
        rows.dict_row = object()
        spec = importlib.util.spec_from_file_location(
            "storage_under_test", Path("postgres_storage.py")
        )
        self.storage = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"psycopg": driver, "psycopg.rows": rows}):
            spec.loader.exec_module(self.storage)
        self.driver = driver
        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection

    def test_temporary_connection_failure_recovers_before_sql(self):
        self.driver.connect.side_effect = [ConnectionErrorForTest(), self.connection]
        with patch.object(self.storage, "_database_url", return_value="private-url"), patch.object(
            self.storage.time, "sleep"
        ) as sleep:
            with self.storage._connect() as connection:
                connection.execute("SELECT 1")
        self.assertEqual(self.driver.connect.call_count, 2)
        self.connection.execute.assert_called_once_with("SELECT 1")
        sleep.assert_called_once_with(2)

    def test_exhausted_connection_failure_releases_the_slot(self):
        self.driver.connect.side_effect = ConnectionErrorForTest()
        with patch.object(self.storage, "_database_url", return_value="private-url"), patch.object(
            self.storage.time, "sleep"
        ) as sleep:
            with self.assertRaises(ConnectionErrorForTest):
                with self.storage._connect():
                    self.fail("A transaction cannot start without a connection.")
        self.assertEqual(self.driver.connect.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertTrue(self.storage._CONNECTION_SLOTS.acquire(blocking=False))
        self.storage._CONNECTION_SLOTS.release()

    def test_authentication_and_transaction_failures_are_not_replayed(self):
        error = ConnectionErrorForTest()
        error.sqlstate = "28P01"
        self.driver.connect.side_effect = error
        with patch.object(self.storage, "_database_url", return_value="private-url"), patch.object(
            self.storage.time, "sleep"
        ) as sleep:
            with self.assertRaises(ConnectionErrorForTest):
                with self.storage._connect():
                    pass
            self.assertEqual(self.driver.connect.call_count, 1)
            sleep.assert_not_called()

            self.driver.connect.reset_mock(side_effect=True)
            self.driver.connect.return_value = self.connection
            self.connection.__exit__.side_effect = ConnectionErrorForTest()
            with self.assertRaises(ConnectionErrorForTest):
                with self.storage._connect() as connection:
                    connection.execute("UPDATE example SET value = value + 1")
            self.driver.connect.assert_called_once()
            self.connection.execute.assert_called_once()

    def test_state_save_retries_a_lost_commit_with_identical_compressed_bytes(self):
        self.driver.connect.return_value = self.connection
        self.connection.__exit__.side_effect = [ConnectionErrorForTest(), False]
        with patch.object(self.storage, "_database_url", return_value="private-url"), patch.object(
            self.storage.time, "sleep"
        ) as sleep, patch.object(self.storage.gzip, "compress", wraps=self.storage.gzip.compress) as compress:
            saved = self.storage.save_state("fast-test-bot2", {"products": {}}, attempts=4)

        self.assertEqual(self.driver.connect.call_count, 2)
        first, second = self.connection.execute.call_args_list
        self.assertEqual(first, second)
        self.assertEqual(len(first.args[1][1]), saved)
        compress.assert_called_once()
        sleep.assert_called_once_with(2)

    def test_experimental_state_save_opens_at_most_four_new_connections(self):
        self.driver.connect.side_effect = ConnectionErrorForTest()
        with patch.object(self.storage, "_database_url", return_value="private-url"), patch.object(
            self.storage.time, "sleep"
        ) as sleep, self.assertRaises(ConnectionErrorForTest):
            self.storage.save_state("fast-test-bot2", {"products": {}}, attempts=4)

        self.assertEqual(self.driver.connect.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 5, 10])
        self.assertTrue(all(call.kwargs["connect_timeout"] == 8 for call in self.driver.connect.call_args_list))

    def test_readiness_executes_a_query_after_retrying_a_connection(self):
        self.driver.connect.side_effect = [ConnectionErrorForTest(), self.connection]
        with patch.object(self.storage, "_database_url", return_value="private-url"), patch.object(
            self.storage.time, "sleep"
        ):
            self.storage.check_database_ready()
        self.assertEqual(self.driver.connect.call_count, 2)
        self.assertEqual(self.driver.connect.call_args.kwargs["connect_timeout"], 5)
        self.connection.execute.assert_any_call("SET LOCAL statement_timeout = '5s'")
        self.connection.execute.assert_called_with("SELECT 1")

    def test_readiness_failure_does_not_expose_driver_details(self):
        self.driver.connect.side_effect = ConnectionErrorForTest("private-url")
        with patch.object(self.storage, "_database_url", return_value="private-url"), patch.object(
            self.storage.time, "sleep"
        ), self.assertRaises(SystemExit) as failure:
            self.storage.check_database_ready()
        self.assertIn("Oracle PostgreSQL readiness check failed", str(failure.exception))
        self.assertNotIn("private-url", str(failure.exception))
        self.connection.execute.assert_not_called()

    def test_logs_ssh_status_once_for_postgres_retries(self):
        with patch.dict(self.storage.os.environ, {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": "runner"}), (
            patch("ssh_tunnel.control_is_ready", return_value=True)
        ) as status, patch("builtins.print") as log:
            self.storage.log_tunnel_on_first_retry(ConnectionErrorForTest())
            self.storage.log_tunnel_on_first_retry(ConnectionErrorForTest())
        status.assert_called_once_with(Path("runner/oracle_pg_tunnel.sock"))
        log.assert_called_once_with(
            "PostgreSQL connection retry (ConnectionErrorForTest); SSH control socket responding.",
            flush=True,
        )

    def test_reuses_connection_but_finishes_each_transaction(self):
        self.connection.closed = False
        self.driver.connect.return_value = self.connection
        with patch.dict("os.environ", {"POSTGRES_REUSE_CONNECTIONS": "true"}), patch.object(
            self.storage, "_database_url", return_value="private-url"
        ):
            for _ in range(2):
                with self.storage._connect() as connection:
                    connection.execute("SELECT 1")
        self.driver.connect.assert_called_once()
        self.assertEqual(self.connection.transaction.call_count, 2)
        self.assertEqual(self.connection.transaction.return_value.__exit__.call_count, 2)
        self.connection.close.assert_not_called()

    def test_reopens_a_stale_connection_before_yielding(self):
        self.connection.closed = False
        replacement = MagicMock()
        replacement.closed = False
        self.connection.transaction.return_value.__enter__.side_effect = ConnectionErrorForTest()
        self.driver.connect.return_value = replacement
        self.storage._IDLE_CONNECTIONS.append(("private-url", self.connection, self.storage.time.monotonic()))
        with patch.dict("os.environ", {"POSTGRES_REUSE_CONNECTIONS": "true"}), patch.object(
            self.storage, "_database_url", return_value="private-url"
        ):
            with self.storage._connect() as connection:
                connection.execute("SELECT 1")
        self.driver.connect.assert_called_once()
        self.connection.close.assert_called_once()
        self.connection.execute.assert_not_called()
        replacement.execute.assert_called_once_with("SELECT 1")

    def test_does_not_replay_sql_after_a_commit_failure(self):
        self.connection.closed = False
        self.driver.connect.return_value = self.connection
        self.connection.transaction.return_value.__exit__.side_effect = ConnectionErrorForTest()
        with patch.dict("os.environ", {"POSTGRES_REUSE_CONNECTIONS": "true"}), patch.object(
            self.storage, "_database_url", return_value="private-url"
        ), self.assertRaises(ConnectionErrorForTest):
            with self.storage._connect() as connection:
                connection.execute("UPDATE example SET value = value + 1")
        self.driver.connect.assert_called_once()
        self.connection.execute.assert_called_once()
        self.connection.close.assert_called_once()
        self.assertEqual(self.storage._IDLE_CONNECTIONS, [])
