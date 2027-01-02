"""Read experimental PostgreSQL tracking snapshots with bounded, repeatable reads."""

import asyncio
import gzip
import json
import os
import sys
import zlib
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

from retry_policy import RETRY_DELAYS_SECONDS


CHUNK_BYTES = 4 * 1024 * 1024
READ_TIMEOUT = 35
READ_RETRY_DELAYS = RETRY_DELAYS_SECONDS
TRANSFER_QUEUE_TIMEOUT = 300

SNAPSHOT_INFO = """
    SELECT xmin::text AS version, ctid::text AS row_id,
           octet_length(payload_gzip) AS size
    FROM public.bot_state
    WHERE bot_id = %s
"""

SNAPSHOT_CHUNK = """
    SELECT substring(payload_gzip FROM %s FOR %s) AS chunk
    FROM public.bot_state
    WHERE bot_id = %s AND xmin::text = %s AND ctid = %s::tid
"""

SAVE_SNAPSHOT = """
    INSERT INTO public.bot_state (bot_id, payload_gzip, updated_at)
    VALUES (%s, %b, now())
    ON CONFLICT (bot_id) DO UPDATE
        SET payload_gzip = EXCLUDED.payload_gzip, updated_at = EXCLUDED.updated_at
    RETURNING bot_id
"""


@asynccontextmanager
async def snapshot_transfer(statement):
    """Run only one large snapshot query at a time on the workflow's SSH tunnel."""
    directory = os.getenv("FAST_SCAN_PHASE_DIR")
    if not directory or statement not in (SNAPSHOT_CHUNK, SAVE_SNAPSHOT):
        yield
        return

    try:
        import fcntl
    except ImportError:
        yield
        return

    # Closing the descriptor also releases the lock if GitHub stops a scanner.
    with (Path(directory) / "postgres-snapshot.lock").open("a+b") as lock:
        async with asyncio.timeout(TRANSFER_QUEUE_TIMEOUT):
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


class SnapshotChanged(Exception):
    """One of the reads observed a newer row version."""


class SnapshotReader:
    def __init__(self, connect, transient_errors, *, timeout=None, retry_delays=None):
        self.connect = connect
        self.transient_errors = (TimeoutError, *transient_errors)
        self.connection = None
        self.timeout = READ_TIMEOUT if timeout is None else timeout
        self.retry_delays = READ_RETRY_DELAYS if retry_delays is None else retry_delays

    async def close(self):
        if self.connection is not None:
            connection, self.connection = self.connection, None
            await connection.close()

    async def _query(self, statement, parameters):
        if self.connection is None:
            self.connection = await self.connect()
        cursor = await self.connection.execute(statement, parameters, binary=statement == SNAPSHOT_CHUNK)
        return await cursor.fetchone()

    async def _read_once(self, statement, parameters):
        async with snapshot_transfer(statement):
            pending = asyncio.create_task(self._query(statement, parameters))
            try:
                return await asyncio.wait_for(asyncio.shield(pending), timeout=self.timeout)
            finally:
                if not pending.done():
                    # Discard the stalled connection before cancelling its local
                    # task so cleanup does not wait for a server cancellation.
                    try:
                        await self.close()
                    finally:
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)

    async def read(self, statement, parameters, label):
        for attempt in range(len(self.retry_delays) + 1):
            try:
                return await self._read_once(statement, parameters)
            except self.transient_errors as error:
                await self.close()
                sqlstate = getattr(error, "sqlstate", None) or ""
                if attempt == len(self.retry_delays) or sqlstate.startswith(("28", "3D")):
                    raise RuntimeError(f"{label} failed ({type(error).__name__}).") from None
                delay = self.retry_delays[attempt]
                print(f"{label}: attempt {attempt + 1} failed ({type(error).__name__}); retrying in {delay}s.")
                await asyncio.sleep(delay)


async def read_snapshot(bot_id, read):
    started = monotonic()
    for version_attempt in range(2):
        info = await read(SNAPSHOT_INFO, (bot_id,), f"{bot_id} snapshot metadata")
        if info is None:
            raise RuntimeError(f"No saved PostgreSQL tracking state exists for {bot_id}.")
        size = info["size"]
        if not isinstance(size, int) or size < 1:
            raise RuntimeError(f"Saved PostgreSQL tracking state for {bot_id} is empty.")

        packed = bytearray()
        chunks = (size + CHUNK_BYTES - 1) // CHUNK_BYTES
        try:
            for index, offset in enumerate(range(0, size, CHUNK_BYTES), start=1):
                length = min(CHUNK_BYTES, size - offset)
                row = await read(
                    SNAPSHOT_CHUNK,
                    (offset + 1, length, bot_id, info["version"], info["row_id"]),
                    f"{bot_id} snapshot chunk {index}/{chunks}",
                )
                if row is None:
                    raise SnapshotChanged()
                if row["chunk"] is None or len(row["chunk"]) != length:
                    raise RuntimeError(f"Invalid length for {bot_id} snapshot chunk {index}/{chunks}.")
                packed.extend(row["chunk"])
                directory = os.getenv("FAST_SCAN_PHASE_DIR")
                if directory:
                    (Path(directory) / f"{bot_id}.snapshot-progress").touch()
            break
        except SnapshotChanged as error:
            if version_attempt:
                raise RuntimeError(f"PostgreSQL tracking state changed twice while reading {bot_id}.") from error
            print(f"{bot_id}: tracking state was replaced during download; reading the new version.")

    transferred = monotonic()
    try:
        payload = json.loads(gzip.decompress(packed))
    except (OSError, EOFError, ValueError, zlib.error) as error:
        raise RuntimeError(f"Saved PostgreSQL tracking state for {bot_id} is unreadable.") from error
    if not isinstance(payload, dict):
        raise RuntimeError(f"Saved PostgreSQL tracking state for {bot_id} is not a JSON object.")
    payload.setdefault("products", {})
    payload.setdefault("scan_state", {})
    print(
        f"{bot_id}: received {size:,} tracking bytes in {chunks} chunks "
        f"({transferred - started:.2f}s transfer, {monotonic() - transferred:.2f}s decode)."
    )
    if os.getenv("FAST_BACKUP_DIR"):
        import fast_backup
        fast_backup.confirmed(bot_id, packed)
    return payload


async def probe_snapshot_read(bot_ids, read):
    """Transfer one full chunk before starting the three snapshot downloads."""
    largest = None
    for bot_id in bot_ids:
        info = await read(SNAPSHOT_INFO, (bot_id,), f"{bot_id} preflight metadata")
        if not info or not isinstance(info["size"], int) or info["size"] < 1:
            raise RuntimeError(f"No readable PostgreSQL tracking snapshot exists for {bot_id}.")
        if largest is None or info["size"] > largest[1]["size"]:
            largest = bot_id, info

    bot_id, info = largest
    length = min(info["size"], CHUNK_BYTES)
    started = monotonic()
    row = await read(SNAPSHOT_CHUNK, (1, length, bot_id, info["version"], info["row_id"]),
                     f"{bot_id} preflight snapshot chunk")
    chunk = row["chunk"] if row else None
    if chunk is None or len(chunk) != length or not chunk.startswith(b"\x1f\x8b"):
        raise RuntimeError(f"The PostgreSQL preflight chunk for {bot_id} was incomplete or changed.")
    print(f"PostgreSQL snapshot preflight read {length:,} bytes for {bot_id} in {monotonic() - started:.2f}s.")


def snapshot_connection(statement_timeout):
    import psycopg
    from postgres_storage import _database_url
    from psycopg.rows import dict_row

    async def connect():
        return await psycopg.AsyncConnection.connect(
            _database_url(), row_factory=dict_row, autocommit=True,
            connect_timeout=15, options=f"-c statement_timeout={statement_timeout}",
        )

    return connect, (psycopg.OperationalError, psycopg.errors.QueryCanceled)


async def _load_state(bot_id):
    reader = SnapshotReader(*snapshot_connection(25000))
    try:
        return await read_snapshot(bot_id, reader.read)
    finally:
        await reader.close()


async def _check_snapshot_readiness():
    from search_retry_rounds import SCANNER_IDS

    reader = SnapshotReader(*snapshot_connection(25000))
    try:
        async with asyncio.timeout(240):
            await probe_snapshot_read(SCANNER_IDS, reader.read)
    finally:
        await reader.close()


async def save_state(bot_id, payload):
    # Freeze the exact state on the event loop before workers can change it.
    started = monotonic()
    snapshot = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    frozen = monotonic()
    packed = await asyncio.to_thread(gzip.compress, snapshot, compresslevel=6)
    compressed = monotonic()
    if sys.platform == "win32":
        # Playwright needs the main Proactor loop; psycopg needs a Selector loop.
        await asyncio.to_thread(_write_with_selector, bot_id, packed)
    else:
        try:
            await _write_snapshot(bot_id, packed)
        except Exception:
            if os.getenv("FAST_BACKUP_DIR"):
                import fast_backup
                await asyncio.to_thread(fast_backup.stage, bot_id, packed)
            raise
        if os.getenv("FAST_BACKUP_DIR"):
            import fast_backup
            fast_backup.confirmed(bot_id, packed)
            fast_backup.note(f"{bot_id} — saved to PostgreSQL ({len(packed):,} compressed bytes).")
    print(
        f"{bot_id}: saved {len(packed):,} tracking bytes "
        f"({frozen - started:.2f}s serialize, {compressed - frozen:.2f}s compress, "
        f"{monotonic() - compressed:.2f}s write)."
    )
    return len(packed)


def _write_with_selector(bot_id, packed):
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(_write_snapshot(bot_id, packed))


async def _write_snapshot(bot_id, packed):
    writer = SnapshotReader(*snapshot_connection(60000), timeout=75, retry_delays=RETRY_DELAYS_SECONDS[:3])
    try:
        await writer.read(SAVE_SNAPSHOT, (bot_id, packed), f"{bot_id} snapshot save")
    finally:
        await writer.close()


def load_state(bot_id):
    """Load the current snapshot before the scanner starts its main event loop."""
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        return runner.run(_load_state(bot_id))


if __name__ == "__main__":
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    try:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            runner.run(_check_snapshot_readiness())
    except Exception as error:
        reason = str(error) if type(error) is RuntimeError else type(error).__name__
        print(f"::error title=PostgreSQL snapshot preflight failed::{reason} Scanners were not started.", flush=True)
        sys.exit(1)
