import asyncio
import gzip
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
import zipfile

from cryptography.exceptions import InvalidTag
import fast_backup as backup
import fast_tracking_state as state


class EmergencyBackupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / ".ssh").mkdir()
        (root / ".ssh/oracle_pg_key").write_bytes(os.urandom(100))
        home = patch.object(Path, "home", return_value=root)
        home.start()
        self.addCleanup(home.stop)
        env = patch.dict(os.environ, FAST_BACKUP_DIR=str(root / "backups"),
                         GITHUB_REPOSITORY_ID="42", GITHUB_RUN_ID="56", GITHUB_STEP_SUMMARY="")
        env.start()
        self.addCleanup(env.stop)
        self.bot = "fast-test-bot1"
        self.old = gzip.compress(b'{"v":1}')
        self.new = gzip.compress(b'{"v":2}')
        self.db = {bot: self.old for bot in backup.BOTS}
        self.writes = 0
        backup.bases.clear()
        for bot in backup.BOTS:
            backup.confirmed(bot, self.old)

    async def read(self, sql, args, label):
        if sql == backup.CURRENT:
            return {"digest": hashlib.sha256(self.db[args[0]]).digest()}
        self.assertEqual(sql, backup.RESTORE)
        packed, bot, parents = args
        self.assertIn(hashlib.sha256(self.db[bot]).digest(), parents)
        self.writes += 1
        self.db[bot] = packed

    def api(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for path in backup.directory().glob("*.enc"):
                archive.write(path, path.name)
        def request(method, path="", **params):
            if not path:
                run = dict(id=56, head_branch="main", head_repository_id=42)
                item = dict(id=123, name=backup.NAME, expired=False, workflow_run=run)
                listing = Mock()
                listing.json.return_value = {"artifacts": [
                    item, dict(item, id=124, name="scan-link-report"),
                    dict(item, id=125, workflow_run=dict(run, head_repository_id=43)),
                    dict(item, id=126, workflow_run=dict(run, head_branch="experiment")),
                    dict(item, id=127, expired=True)]}
                return listing
            self.assertIn((method, path), [("GET", "/123/zip"), ("DELETE", "/123")])
            return Mock(content=data.getvalue())
        return patch.object(backup, "api", side_effect=request)

    async def test_recover_all_then_delete_only_matching_artifact(self):
        for bot in backup.BOTS:
            backup.stage(bot, self.new)
        self.db[self.bot] = self.new  # timeout following a successful commit
        with self.api() as api:
            await backup.recover(self.read)
            self.assertEqual(self.writes, 2)
            self.assertEqual(set(self.db.values()), {self.new})
            api.assert_called_with("DELETE", "/123")

    async def test_decline_stale_overwrite_and_keep_bundle(self):
        backup.stage(self.bot, self.new)
        self.db[self.bot] = gzip.compress(b'{"v":3}')
        with self.api() as api, self.assertRaises(RuntimeError):
            await backup.recover(self.read)
        self.assertEqual(self.writes, 0)
        self.assertFalse(any(c.args[0] == "DELETE" for c in api.call_args_list))

    async def test_tamper_or_wrong_run_never_deletes(self):
        backup.stage(self.bot, self.new)
        path = next(backup.directory().glob("*.enc"))
        data = path.read_bytes()
        with self.assertRaises(InvalidTag):
            backup.unseal(data, self.bot, 57)
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with self.api() as api, self.assertRaises(InvalidTag):
            await backup.recover(self.read)
        self.assertEqual(self.writes, 0)
        self.assertFalse(any(c.args[0] == "DELETE" for c in api.call_args_list))

    async def test_four_attempts_stage_then_normal_save_removes_local_copy(self):
        with patch.object(state.sys, "platform", "linux"), \
                patch.object(state, "snapshot_connection", return_value=(AsyncMock(), ())), \
                patch.object(state.SnapshotReader, "_read_once", side_effect=TimeoutError) as query, \
                patch.object(asyncio, "sleep", new_callable=AsyncMock):
            with self.assertRaises(RuntimeError):
                await state.save_state(self.bot, {"v": 2})
            self.assertEqual(query.await_count, 4)
            self.assertEqual(len(list(backup.directory().glob("*.enc"))), 1)
            query.side_effect = None
            await state.save_state(self.bot, {"v": 3})
            self.assertFalse(list(backup.directory().glob("*.enc")))

    async def test_missing_confirmation_retains_backup(self):
        backup.stage(self.bot, self.new)
        async def lost(sql, args, label):
            if sql == backup.CURRENT:
                return await self.read(sql, args, label)
        with self.api() as api, self.assertRaises(RuntimeError):
            await backup.recover(lost)
        self.assertFalse(any(c.args[0] == "DELETE" for c in api.call_args_list))

    async def test_cleanup_retry_does_not_repeat_write(self):
        backup.stage(self.bot, self.new)
        with self.api() as api:
            original = api.side_effect
            def interrupted(method, *args, **kwargs):
                if method == "DELETE":
                    raise RuntimeError("offline")
                return original(method, *args, **kwargs)
            api.side_effect = interrupted
            with self.assertRaises(RuntimeError):
                await backup.recover(self.read)
            api.side_effect = original
            await backup.recover(self.read)
            api.assert_called_with("DELETE", "/123")
            self.assertEqual(self.writes, 1)


if __name__ == "__main__":
    unittest.main()
