"""Read experimental PostgreSQL tracking snapshots with bounded, repeatable reads."""

import asyncio
import gzip
import json
import sys
import zlib
from time import monotonic


CHUNK_BYTES = 8 * 1024 * 1024
READ_TIMEOUT = 20
READ_RETRY_DELAYS = (2, 4)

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


class SnapshotChanged(Exception):
    """One of the reads observed a newer row version."""


class SnapshotReader:
    def __init__(self, connect, transient_errors):
        self.connect = connect
        self.transient_errors = (TimeoutError, *transient_errors)
        self.connection = None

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
        pending = asyncio.create_task(self._query(statement, parameters))
        try:
            return await asyncio.wait_for(asyncio.shield(pending), timeout=READ_TIMEOUT)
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
        for attempt in range(len(READ_RETRY_DELAYS) + 1):
            try:
                return await self._read_once(statement, parameters)
            except self.transient_errors as error:
                await self.close()
                sqlstate = getattr(error, "sqlstate", None) or ""
                if attempt == len(READ_RETRY_DELAYS) or sqlstate.startswith(("28", "3D")):
                    raise RuntimeError(f"Could not read {label} ({type(error).__name__}).") from None
                delay = READ_RETRY_DELAYS[attempt]
                print(f"{label}: read attempt {attempt + 1} failed ({type(error).__name__}); retrying in {delay}s.")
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
    return payload


async def _load_state(bot_id):
    import psycopg
    from postgres_storage import _database_url
    from psycopg.rows import dict_row

    async def connect():
        return await psycopg.AsyncConnection.connect(
            _database_url(), row_factory=dict_row, autocommit=True,
            connect_timeout=8, options="-c statement_timeout=15000",
        )

    reader = SnapshotReader(connect, (psycopg.OperationalError, psycopg.errors.QueryCanceled))
    try:
        return await read_snapshot(bot_id, reader.read)
    finally:
        await reader.close()


def load_state(bot_id):
    """Load the current snapshot before the scanner starts its main event loop."""
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        return runner.run(_load_state(bot_id))
