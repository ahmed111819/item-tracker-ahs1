"""Emergency snapshots for the serialized main-branch fast scanner workflow."""
import asyncio
import hashlib
import io
import os
from pathlib import Path
import time
import zipfile

from retry_policy import RETRY_DELAYS_SECONDS

NAME = "amazon-fast-pending-v1"
BOTS = {f"fast-test-bot{i}" for i in (1, 2, 3)}
CURRENT = "SELECT sha256(payload_gzip) AS digest FROM public.bot_state WHERE bot_id = %s"
RESTORE = """
    UPDATE public.bot_state SET payload_gzip = %b, updated_at = now()
    WHERE bot_id = %s AND sha256(payload_gzip) = ANY(%s::bytea[])
    RETURNING bot_id
"""
# One scanner process per bot. A timeout may have happened after COMMIT.
bases = {}


def directory():
    return Path(os.environ["FAST_BACKUP_DIR"])


def note(message):
    print(message, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            print("- " + message, file=output)


def confirmed(bot, packed):
    bases[bot] = [hashlib.sha256(packed).digest()]
    (directory() / (bot + ".enc")).unlink(missing_ok=True)


def cipher():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    # Derive an independent key from the existing high-entropy tunnel secret.
    secret = (Path.home() / ".ssh/oracle_pg_key").read_bytes().strip()
    if len(secret) < 64:
        raise ValueError("Missing tunnel key")
    return AESGCM(HKDF(algorithm=hashes.SHA256(), length=32,
                       salt=os.environ["GITHUB_REPOSITORY_ID"].encode(),
                       info=NAME.encode()).derive(secret))


def context(bot, run):
    return f"{NAME}/{int(run)}/{bot}".encode()


def stage(bot, packed):
    if bot not in BOTS or not bases.get(bot):
        raise ValueError("Missing PostgreSQL base snapshot")
    nonce = os.urandom(12)
    parents = b"".join(bases[bot])
    body = len(parents).to_bytes(4, "big") + parents + packed
    data = cipher().encrypt(nonce, body, context(bot, os.environ["GITHUB_RUN_ID"]))
    folder = directory()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = folder / (bot + ".tmp")
    tmp.write_bytes(nonce + data)
    tmp.replace(folder / (bot + ".enc"))
    bases[bot].append(hashlib.sha256(packed).digest())
    note(f"{bot} — PostgreSQL save failed. Encrypted snapshot staged for upload.")


def unseal(data, bot, run):
    body = cipher().decrypt(data[:12], data[12:], context(bot, run))
    size = int.from_bytes(body[:4], "big")
    if size < 32 or size % 32 or body[4+size:6+size] != b"\x1f\x8b":
        raise ValueError("Invalid encrypted snapshot")
    return [body[i:i+32] for i in range(4, 4+size, 32)], body[4+size:]


def api(method, suffix="", **params):
    import requests

    url = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts{suffix}"
    for attempt in range(len(RETRY_DELAYS_SECONDS) + 1):
        try:
            # requests strips Authorization on cross-host download redirects.
            response = requests.request(method, url, params=params, timeout=(10, 90),
                                        headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"]})
            if method == "DELETE" and response.status_code in (204, 404):
                return
            if method == "GET" and response.status_code == 200:
                return response
        except requests.RequestException:
            pass  # Do not log signed download URLs.
        if attempt < len(RETRY_DELAYS_SECONDS):
            time.sleep(RETRY_DELAYS_SECONDS[attempt])
    raise RuntimeError(f"GitHub artifact {method} failed after retries")


def pending():
    found = {}
    page = 1
    while True:
        batch = api("GET", name=NAME, per_page=100, page=page).json()["artifacts"]
        for item in batch:
            run = item.get("workflow_run") or {}
            if (item["name"] == NAME and not item["expired"] and run.get("head_branch") == "main"
                    and str(run.get("head_repository_id")) == os.environ["GITHUB_REPOSITORY_ID"]):
                found[int(item["id"])] = int(run["id"])
        if len(batch) < 100:
            return sorted(found.items())
        page += 1


async def restore_one(read, bot, parents, packed):
    target = hashlib.sha256(packed).digest()

    async def digest():
        row = await read(CURRENT, (bot,), f"{bot} recovery digest")
        return row["digest"] if row else None

    before = await digest()
    if before == target:
        return "already committed"
    if before not in parents:
        raise RuntimeError(f"{bot} database changed independently. Backup retained.")
    await read(RESTORE, (packed, bot, parents), f"{bot} recovery write")
    if await digest() != target:
        raise RuntimeError(f"{bot} recovery verification failed. Backup retained.")
    return "restored and verified"


async def recover(read):
    artifacts = pending()
    if not artifacts:
        note("PostgreSQL — no pending fast scanner backups.")
    for artifact, run in artifacts:
        path = f"/{artifact}"
        blob = api("GET", path + "/zip").content
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            names = archive.namelist()
            if not names or len(names) != len(set(names)) or not set(names) <= {b+".enc" for b in BOTS}:
                raise ValueError("Unexpected backup contents")
            for name in names:
                bot = name[:-4]
                parents, packed = unseal(archive.read(name), bot, run)
                result = await restore_one(read, bot, parents, packed)
                note(f"{bot} — {result} in PostgreSQL (artifact {artifact}).")
        # Replays after an interrupted DELETE are safe because we verify the target digest.
        api("DELETE", path)
        note(f"Verified all snapshots. Removed backup artifact {artifact}.")


async def main():
    from fast_tracking_state import SnapshotReader, snapshot_connection

    reader = SnapshotReader(*snapshot_connection(60000), timeout=75)
    try:
        await recover(reader.read)
    except Exception:
        note("Backup recovery or cleanup incomplete. Retry before scanning.")
        raise
    finally:
        await reader.close()


if __name__ == "__main__":
    asyncio.run(main())
