# ============================================================
# CELL 2 — AMAZON SCANNER (BOT1)
# RESULT-COUNT PAGE PLANNING + SHARED CONCURRENCY
# 4 RETRIES PER PAGE
# 40%+ COUPON/PROMOTION ALERTS + VERIFIED PRICE-DROP ALERTS
# ============================================================

import asyncio
import base64
import gzip
import html
import json
import os
import re
import requests
import random
import time
from postgres_storage import (
    assert_storage_ready,
    alert_was_sent,
    check_product_block,
    finish_product_block_release,
    load_product_blocks,
    finish_alert as postgres_finish_alert,
    load_state as load_postgres_state,
    reserve_alert as postgres_reserve_alert,
    save_state as save_postgres_state,
)

from datetime import datetime
from urllib.parse import urljoin
from playwright.async_api import async_playwright
from fast_search_fetch import fetch_search_page
from telegram_product_buttons import edit_product_keyboard, product_keyboard
from deal_offer_rules import (
    offer_payable_details, record_unrecognized, reviewed_promotion_details, select_qualifying_offer,
)
from scan_pagination import RepeatedPages, next_page_url, prioritized_searches, retry_failed_page
from promotion_digest import record_promotion_links
from scan_link_report import classify_card_for_report, new_page_metrics, record_event
from deal_parser_v2 import classify_deals, extract_reference_price as parse_reference_price, parse_price as parse_deal_price


# ------------------------------------------------------------
# TELEGRAM SETTINGS — paste your values here as usual
# ------------------------------------------------------------

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_MESSAGE_THREAD_ID = int(os.environ.get("TELEGRAM_MESSAGE_THREAD_ID", "13094"))
TELEGRAM_READY = bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)
if not TELEGRAM_READY:
    raise RuntimeError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in GitHub Actions secrets.")

# ------------------------------------------------------------
# AMAZON SEARCH LINKS
# ------------------------------------------------------------

SEARCH_URLS = [
    # Link 1
    "https://www.amazon.sa/s?k=%D8%B9%D8%A7%D9%85&s=price-asc-rank&crid=KYEJZB6U9R34&qid=1791555435&sprefix=%252Caps%252C274&xpid=vA-56XcT-7YjF&ref=sr_st_price-asc-rank&ds=v1%253AOSs3cNcUkeJgw5Z%252FAYcLGD29XIr9o5n%252BvlZvtKnOMm8",
    # Link اجهزة امازون
    "https://www.amazon.sa/s?i=amazon-devices&rh=n%3A12794852031&s=price-asc-rank&fs=true&qid=1791558197&ref=sr_st_price-asc-rank&ds=v1%3A8lN2JnN7E16hrKP6G73vIzygLtQ7auCCc%2B9ljKWfUBQ",
    # Link التجميل
    "https://www.amazon.sa/s?i=beauty&rh=n%3A12462991031%2Cp_98%3A16895730031%2Cp_n_deal_type%3A26902957031&s=price-asc-rank&dc&fs=true&qid=1794215473&rnid=16641811031&ref=sr_nr_p_6_1&ds=v1%3AULawr2SSqh8hJX%2FW9QxwA4XqzREUlPihyVdD6tXZc7s",
    # Link 14
    "https://www.amazon.sa/s?i=merchant-items&me=A2XPWB6MYN7ZDK&rh=p_98%3A16895730031%2Cp_n_deal_type%3A26902956031&s=price-asc-rank&dc&qid=1794216557&rnid=26902955031&ref=sr_nr_p_n_deal_type_1&ds=v1%3Av6dRtoip2ojvl7lxRP3h5i9ic%2FcxeR7sI%2B10%2FLIgxzw",
# Electronics and accessories
    "https://www.amazon.sa/s?i=merchant-items&me=A2XPWB6MYN7ZDK&s=price-asc-rank&qid=1793719511&ref=sr_st_price-asc-rank&ds=v1%3A9EN%2FFcv2qgJdXNgHGfXDzTjE%2FrbJNBUxmiEtEfZVgzE",
    "https://www.amazon.sa/s?k=earphones&low-price=&high-price=155",
    "https://www.amazon.sa/s?k=computer+mouse&low-price=&high-price=155",
    "https://www.amazon.sa/s?k=bluetooth&low-price=&high-price=155",
    "https://www.amazon.sa/s?k=keyboard&low-price=&high-price=155",
    "https://www.amazon.sa/s?k=phone+charger&low-price=&high-price=155",
    "https://www.amazon.sa/s?k=power+bank&low-price=&high-price=155",
    "https://www.amazon.sa/s?k=%D8%B3%D9%85%D8%A7%D8%B9%D9%87+%D8%A7%D8%B0%D9%86&rh=p_36%3A-14500%2Cp_98%3A16895730031%2Cp_n_fulfilled_by_amazon%3A16895730031&dc&crid=3NYABD3ONAL73&qid=1788881287&rnid=16895729031&ref=sr_nr_p_n_fulfilled_by_amazon_1&ds=v1%3AP9hvA63GBQOWAOb%2Bco6oxkuBc6weIkk9jRcfd3vPSik",
    "https://www.amazon.sa/s?k=%D8%B3%D9%84%D9%83+%D8%B4%D8%A7%D8%AD%D9%86&rh=p_98%3A16895730031%2Cp_n_deal_type%3A210770220031&dc&crid=2RH8PQJ145LBJ&qid=1788732731&rnid=26902955031&sprefix=%D8%B3%D9%84%D9%83+%D8%B4%D8%A7%D8%AD%D9%86%2Caps%2C242&ref=sr_nr_p_n_deal_type_4&ds=v1%3AclDDXn1TaOHlaLYxkoaIfh41TJrhSJl8PIoVjdpVeDk",
    "https://www.amazon.sa/s?k=%D8%A8%D8%A7%D9%88%D8%B1+%D8%A8%D8%A7%D9%86%D9%83&rh=p_n_fulfilled_by_amazon%3A16895730031&dc&qid=1788881222&rnid=16895729031&ref=sr_nr_p_n_fulfilled_by_amazon_1&ds=v1%3ASvLV3FRiHqrkloCrY0QY%2B4ldnNi8nJYGzTXQw7NYcK0",
    # الصحة
    "https://www.amazon.sa/s?i=hpc&rh=n%3A12463276031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031&s=price-asc-rank&dc&fs=true&ds=v1%3AIguX2am7OLTAxY9M0l2KsHRMdAuycTH0xTLcLbXem4o&qid=1794850219&ref=sr_ex_n_1",

    "https://www.amazon.sa/s?k=shampoo&rh=p_98%3A16895730031&low-price=&high-price=155",
      # Link التلفزيونات
    "https://www.amazon.sa/s?i=electronics&rh=n%3A16966461031%2Cp_n_deal_type%3A26902957031&s=popularity-rank&dc&fs=true",
    # Link الكاميرات
    "https://www.amazon.sa/s?i=electronics&rh=n%3A16966385031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031&s=price-asc-rank&dc&fs=true",
    # Link سماعات الرأس
    "https://www.amazon.sa/s?i=electronics&rh=n%3A16966390031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031&s=price-asc-rank&dc&fs=true",
    # Link هاي فاي والمعدات الصوتية المنزلية
    "https://www.amazon.sa/s?i=electronics&rh=n%3A12463162031%2Cn%3A16966391031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031&s=price-asc-rank&dc&fs=true",
    # Link السينما المنزلية والتلفزيون والفيديو
    "https://www.amazon.sa/s?keywords=%D9%85%D9%86%D8%AA%D8%AC%D8%A7%D8%AA+%D9%86%D8%B8%D8%A7%D9%85+%D8%A7%D9%84%D9%85%D8%B3%D8%B1%D8%AD+%D8%A7%D9%84%D9%85%D9%86%D8%B2%D9%84%D9%8A+%D9%88%D8%A7%D9%84%D8%AA%D9%84%D9%81%D8%B2%D9%8A%D9%88%D9%86+%D9%88%D8%A7%D9%84%D9%81%D9%8A%D8%AF%D9%8A%D9%88&i=electronics&rh=n%3A16966392031%2Cp_n_deal_type%3A26902957031&dc&c=ts",
      # Link بطاريات وشواحن المنزل
    "https://www.amazon.sa/s?k=%D8%A8%D8%B7%D8%A7%D8%B1%D9%8A%D8%A7%D8%AA+%D9%88%D8%B4%D8%A7%D8%AD%D9%86+%D9%85%D9%86%D8%B2%D9%84%D9%8A%D8%A9&i=electronics&rh=n%3A16966393031%2Cp_n_deal_type%3A26902957031&s=price-asc-rank&dc&c=ts",
    # Link ملحقات الطاقة
    "https://www.amazon.sa/s?i=electronics&rh=n%3A16966395031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031&s=price-asc-rank&dc&fs=true",
    # Link الأجهزة التكنولوجية القابلة للارتداء
    "https://www.amazon.sa/s?i=electronics&rh=n%3A16966397031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031&s=price-asc-rank&dc&fs=true",
]

SEARCH_URLS = [url.strip() for url in SEARCH_URLS if url.strip()]

HOME_URL = "https://www.amazon.sa/"

MIN_DISCOUNT_PERCENT = 30.0
MIN_PROMOTION_DISCOUNT_PERCENT = 30.0
MIN_PRICE_DROP_PERCENT = 50.0

MAX_CONCURRENT_PAGES = 3
PAGE_WORKERS_PER_SEARCH = 3
MAX_PAGES_PER_SEARCH = 200
MAX_ATTEMPTS_PER_PAGE = 4
MAX_CONCURRENT_PRODUCTS = 50
VERBOSE_PRODUCT_LOGS = False
RETRY_DELAYS_SECONDS = [30, 60, 120]


# ------------------------------------------------------------
# BOT ID — MUST BE DIFFERENT IN EACH COLAB
# ------------------------------------------------------------
BOT_ID = "bot1"

# ------------------------------------------------------------
# GitHub Actions database persistence (no Amazon login/session).
# ------------------------------------------------------------
# The production coupon workflow uses PostgreSQL for both tracking state and Telegram deduplication.
# Drive and Supabase helpers below remain only for legacy workflows.
STORAGE_BACKEND = os.environ.get("STORAGE_BACKEND", "drive").strip().lower()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY", "").strip()
SUPABASE_STORAGE_BUCKET = "scanner-state"
if STORAGE_BACKEND not in {"drive", "supabase", "postgres"}:
    raise RuntimeError("STORAGE_BACKEND must be 'drive', 'supabase', or 'postgres'.")
if STORAGE_BACKEND == "postgres" and not os.environ.get("DATABASE_URL", "").strip():
    raise RuntimeError("Set DATABASE_URL in GitHub Actions secrets.")
if STORAGE_BACKEND == "supabase" and (not SUPABASE_URL or not SUPABASE_SECRET_KEY):
    raise RuntimeError("Set SUPABASE_URL and SUPABASE_SECRET_KEY in GitHub Actions secrets.")
import io
import tempfile
import threading
from pathlib import Path
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

GOOGLE_SERVICE_ACCOUNT_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
DRIVE_FOLDER_ID = os.environ.get("DRIVE_AMAZON_SA_FOLDER_ID", "").strip()

BOT_ID = "bot1"
DATA_DIR = os.environ.get("RUNNER_TEMP", tempfile.gettempdir())
TRACKING_NAME = f"amazon_deals_tracking_{BOT_ID}.json"
REGISTRY_NAME = "amazon_deals_sent_registry.json"
TRACKING_FILE = os.path.join(DATA_DIR, TRACKING_NAME)
LEGACY_TRACKING_FILE = os.path.join(DATA_DIR, "amazon_deals_tracking.json")
CENTRAL_ALERTS_FILE = os.path.join(DATA_DIR, REGISTRY_NAME)
CENTRAL_LOCK_FILE = os.path.join(DATA_DIR, "amazon_deals_sent_registry.lock")
os.makedirs(DATA_DIR, exist_ok=True)

_drive = None
_drive_ids = {}
_drive_io_lock = threading.Lock()
def drive_service():
    global _drive
    if _drive is None:
        if not GOOGLE_SERVICE_ACCOUNT_JSON or not DRIVE_FOLDER_ID:
            raise RuntimeError(
                "This bot has no Supabase state yet; provide GOOGLE_SERVICE_ACCOUNT_JSON "
                "and DRIVE_AMAZON_SA_FOLDER_ID once to import its existing Drive data."
            )
        info = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
        credentials = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive"])
        _drive = build("drive", "v3", credentials=credentials, cache_discovery=False)
    return _drive

def drive_id(name, required=False):
    escaped = name.replace("'", "\\'")
    result = drive_service().files().list(
        q=f"'{DRIVE_FOLDER_ID}' in parents and name = '{escaped}' and trashed = false",
        pageSize=100, fields="files(id,name)",
        supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
    found = result.get("files", [])
    if len(found) > 1 or (required and not found):
        raise RuntimeError(f"Expected {'one' if required else 'at most one'} {name} in the shared Drive folder; found {len(found)}.")
    return found[0]["id"] if found else None

def download_drive_json(name, required=False):
    file_id = drive_id(name, required=required)
    _drive_ids[name] = file_id
    if file_id:
        request = drive_service().files().get_media(fileId=file_id, supportsAllDrives=True)
        stream = io.BytesIO()
        downloader = MediaIoBaseDownload(stream, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return stream.getvalue()
    return None

def upload_drive_json(name, local_path):
    """Upload one Drive JSON file, retrying transient rate-limit/server errors."""
    raw = Path(local_path).read_bytes()
    with _drive_io_lock:
        for attempt, delay in enumerate([0, 4, 10, 25], start=1):
            try:
                file_id = _drive_ids.get(name)
                media = MediaIoBaseUpload(io.BytesIO(raw), mimetype="application/json", resumable=False)
                if file_id:
                    drive_service().files().update(fileId=file_id, media_body=media, supportsAllDrives=True).execute()
                else:
                    created = drive_service().files().create(
                        body={"name": name, "parents": [DRIVE_FOLDER_ID]},
                        media_body=media, fields="id", supportsAllDrives=True).execute()
                    _drive_ids[name] = created["id"]
                return
            except Exception as exc:
                status = getattr(getattr(exc, "resp", None), "status", None)
                details = str(exc).lower()
                retryable = (
                    status in {429, 500, 502, 503, 504}
                    or (status == 403 and any(
                        marker in details
                        for marker in ("userratelimitexceeded", "ratelimitexceeded", "rate limit")
                    ))
                )
                if not retryable or attempt == 4:
                    raise
                pause = delay + random.uniform(0.2, 1.5)
                print(
                    f"⚠️ Drive upload for {name} hit a transient error "
                    f"(attempt {attempt}/4); retrying in {pause:.1f}s."
                )
                time.sleep(pause)

def supabase_request(method, resource, **kwargs):
    """Call Supabase Data API and retry transient network/server failures."""
    headers = {
        "apikey": SUPABASE_SECRET_KEY,
        "Content-Type": "application/json",
        **kwargs.pop("headers", {}),
    }
    retryable_statuses = {429, 500, 502, 503, 504, 520, 522, 524}
    for attempt in range(1, 4):
        try:
            response = requests.request(
                method,
                f"{SUPABASE_URL}/rest/v1/{resource}",
                headers=headers,
                timeout=(15, 120),
                **kwargs,
            )
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if attempt == 3:
                raise
            pause = 5 * attempt
            print(
                f"⚠️ Supabase request timed out or disconnected "
                f"(attempt {attempt}/3); retrying in {pause}s."
            )
            time.sleep(pause)
            continue

        if response.status_code in retryable_statuses and attempt < 3:
            pause = 5 * attempt
            print(
                f"⚠️ Supabase returned HTTP {response.status_code} "
                f"(attempt {attempt}/3); retrying in {pause}s."
            )
            time.sleep(pause)
            continue
        break

    if not response.ok:
        raise RuntimeError(
            f"Supabase {method} {resource} failed with HTTP "
            f"{response.status_code}: {response.text[:1000]}"
        )
    return response


def supabase_storage_request(method, object_key, **kwargs):
    """Upload or download one private compressed state object."""
    headers = {
        "apikey": SUPABASE_SECRET_KEY,
        "Authorization": f"Bearer {SUPABASE_SECRET_KEY}",
        **kwargs.pop("headers", {}),
    }
    url = (
        f"{SUPABASE_URL}/storage/v1/object/"
        f"{SUPABASE_STORAGE_BUCKET}/{object_key}"
    )
    retryable_statuses = {429, 500, 502, 503, 504, 520, 522, 524}
    for attempt in range(1, 4):
        try:
            response = requests.request(
                method, url, headers=headers, timeout=(15, 180), **kwargs
            )
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if attempt == 3:
                raise
            pause = 5 * attempt
            print(f"⚠️ Supabase Storage request failed (attempt {attempt}/3); retrying in {pause}s.")
            time.sleep(pause)
            continue
        if response.status_code in retryable_statuses and attempt < 3:
            pause = 5 * attempt
            print(
                f"⚠️ Supabase Storage returned HTTP {response.status_code} "
                f"(attempt {attempt}/3); retrying in {pause}s."
            )
            time.sleep(pause)
            continue
        break
    if not response.ok:
        raise RuntimeError(
            f"Supabase Storage {method} {object_key} failed with HTTP "
            f"{response.status_code}: {response.text[:1000]}"
        )
    return response


def supabase_encode_payload(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=6)
    encoded = base64.b64encode(compressed).decode("ascii")
    print(f"📦 Compressed Supabase state: {len(raw):,} → {len(encoded):,} bytes.")
    return {"_encoding": "gzip+base64", "data": encoded}


def supabase_decode_payload(payload):
    if isinstance(payload, dict) and payload.get("_encoding") == "supabase-storage-gzip":
        object_key = payload.get("object_key")
        expected_key = f"{BOT_ID}.json.gz"
        if object_key != expected_key:
            raise RuntimeError("Supabase bot_state references an unexpected storage object.")
        packed = supabase_storage_request("GET", object_key).content
        decoded = json.loads(gzip.decompress(packed).decode("utf-8"))
        if not isinstance(decoded, dict):
            raise RuntimeError("Decoded Supabase Storage state is not a JSON object.")
        return decoded

    # Read legacy inline rows and migrate them to Storage on the next save.
    if isinstance(payload, dict) and payload.get("_encoding") == "gzip+base64":
        packed = base64.b64decode(payload["data"], validate=True)
        decoded = json.loads(gzip.decompress(packed).decode("utf-8"))
        if not isinstance(decoded, dict):
            raise RuntimeError("Decoded Supabase bot_state payload is not a JSON object.")
        return decoded
    if not isinstance(payload, dict):
        raise RuntimeError("Supabase bot_state payload is not a JSON object.")
    return payload


def supabase_upsert_bot_state(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=6)
    object_key = f"{BOT_ID}.json.gz"
    print(f"📦 Compressed state for Supabase Storage: {len(raw):,} → {len(compressed):,} bytes.")
    supabase_storage_request(
        "POST",
        object_key,
        data=compressed,
        headers={"Content-Type": "application/gzip", "x-upsert": "true"},
    )
    return supabase_request(
        "POST",
        "bot_state?on_conflict=bot_id",
        json={
            "bot_id": BOT_ID,
            "payload": {
                "_encoding": "supabase-storage-gzip",
                "object_key": object_key,
            },
            "updated_at": datetime.now().isoformat(),
        },
        headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )


def load_tracking_from_backend():
    if STORAGE_BACKEND == "postgres":
        assert_storage_ready(BOT_ID)
        payload = load_postgres_state(BOT_ID)
        print(f"✅ Loaded {BOT_ID} tracking state from PostgreSQL.")
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    if STORAGE_BACKEND == "supabase":
        response = supabase_request(
            "GET",
            f"bot_state?select=payload&bot_id=eq.{BOT_ID}",
        )
        rows = response.json()
        if rows:
            payload = supabase_decode_payload(rows[0].get("payload"))
            print(f"✅ Loaded {BOT_ID} tracking state from Supabase.")
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        # One-time migration: seed the new table from the existing Drive file.
        legacy_raw = download_drive_json(TRACKING_NAME, required=True)
        legacy_payload = json.loads(legacy_raw.decode("utf-8"))
        if not isinstance(legacy_payload, dict):
            raise RuntimeError("The existing Drive tracking file is not a JSON object.")
        supabase_upsert_bot_state(legacy_payload)
        print("📦 Imported Bot 1 tracking history from Drive into Supabase.")
        return legacy_raw

    return download_drive_json(TRACKING_NAME, required=True)


tracking_raw = load_tracking_from_backend()
Path(TRACKING_FILE).write_bytes(tracking_raw)

if STORAGE_BACKEND == "postgres":
    registry_migration = [{"migration_key": "legacy_registry_imported"}]
elif STORAGE_BACKEND == "supabase":
    registry_migration = supabase_request(
        "GET",
        "registry_migrations?select=migration_key&migration_key=eq.drive_alert_registry_v1",
    ).json()
else:
    registry_migration = None
if not registry_migration:
    registry_raw = download_drive_json(REGISTRY_NAME, required=False)
    if registry_raw is not None and not os.path.exists(CENTRAL_ALERTS_FILE):
        Path(CENTRAL_ALERTS_FILE).write_bytes(registry_raw)


if TELEGRAM_READY:
    print("✅ Telegram values are set.")
else:
    print("⚠️ Telegram is not configured.")
    print("   Scanning and saving will work; alerts will not be sent.")


# ------------------------------------------------------------
# TRACKING
# ------------------------------------------------------------

LEGACY_TRACKING_FILE = TRACKING_FILE


def load_tracking():
    if not os.path.exists(TRACKING_FILE):
        # On first run, initialize this bot's private tracking file from the
        # legacy history if available. Each bot subsequently writes only its own file.
        source_file = LEGACY_TRACKING_FILE if os.path.exists(LEGACY_TRACKING_FILE) else None
        if source_file:
            try:
                with open(source_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                data.setdefault("products", {})
                data.setdefault("scan_state", {})
                with open(TRACKING_FILE, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                print("📦 Copied legacy tracking history into", TRACKING_FILE)
                return data
            except Exception as e:
                raise RuntimeError("Could not initialize this bot's tracking file from legacy history.") from e
        return {
            "products": {},
            "last_updated": None,
            "scan_state": {},
        }

    try:
        with open(TRACKING_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        data.setdefault("products", {})
        data.setdefault("scan_state", {})
        return data

    except Exception as e:
        # Do not continue with an empty history: that would resend old deals
        # and could overwrite the existing tracking file.
        raise RuntimeError(
            f"Tracking file could not be read ({TRACKING_FILE}). "
            "Fix or restore it before scanning; no new empty history was created."
        ) from e


tracking_data = load_tracking()
ACTIVE_PRODUCT_BLOCKS = load_product_blocks() if STORAGE_BACKEND == "postgres" else {}

# Offers observed during this run. These sets are used to clear old alert
# signatures only after every configured search has completed successfully.
RUN_COUPON_SIGNATURES = {}
RUN_PRICE_DROP_SIGNATURES = {}


def save_tracking(force=False):
    """Save due checkpoints and always flush a forced checkpoint."""
    global _last_tracking_sync, _tracking_dirty
    tracking_data["last_updated"] = datetime.now().isoformat()
    _tracking_dirty = True

    now = time.monotonic()
    sync_due = force or now - _last_tracking_sync >= TRACKING_SYNC_INTERVAL_SECONDS
    # PostgreSQL is the restart source. Avoid serializing its full local copy
    # for every page batch between durable checkpoints.
    if STORAGE_BACKEND == "postgres" and not sync_due:
        return

    # Avoid temp-file rename on the mounted Google Drive filesystem,
    # which can create another Drive item with the same filename.
    with open(TRACKING_FILE, "w", encoding="utf-8") as f:
        json.dump(
            tracking_data,
            f,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        f.flush()
    if not sync_due:
        return

    # Record the attempt even when Drive rejects it, so a persistent 403
    # cannot trigger another upload on every product/page checkpoint.
    _last_tracking_sync = now
    try:
        if STORAGE_BACKEND == "postgres":
            compressed_size = save_postgres_state(BOT_ID, tracking_data)
            print(f"📦 PostgreSQL state row updated: {compressed_size:,} compressed bytes.")
        elif STORAGE_BACKEND == "supabase":
            supabase_upsert_bot_state(tracking_data)
        else:
            upload_drive_json(TRACKING_NAME, TRACKING_FILE)
    except Exception as exc:
        print(f"⚠️ {STORAGE_BACKEND.title()} checkpoint sync deferred: {type(exc).__name__}: {exc}")
        if force:
            raise
        return

    _last_tracking_sync = time.monotonic()
    _tracking_dirty = False


# ------------------------------------------------------------
# SHARED TELEGRAM ALERT REGISTRY (atomic database reservation)
# ------------------------------------------------------------
import time
import uuid

TRACKING_SYNC_INTERVAL_SECONDS = 600
_last_tracking_sync = time.monotonic()
_tracking_dirty = False
RESERVATION_TTL_SECONDS = 1800
REGISTRY_MIGRATION_KEY = "drive_alert_registry_v1"


def supabase_import_legacy_registry():
    marker = supabase_request(
        "GET",
        f"registry_migrations?select=migration_key&migration_key=eq.{REGISTRY_MIGRATION_KEY}",
    ).json()
    if marker:
        print("✅ Shared Telegram alert registry is already in Supabase.")
        return

    if not os.path.exists(CENTRAL_ALERTS_FILE):
        raise RuntimeError("Shared Drive alert registry was not downloaded; refusing to scan.")
    with open(CENTRAL_ALERTS_FILE, "r", encoding="utf-8") as f:
        legacy = json.load(f)
    if not isinstance(legacy, dict) or not isinstance(legacy.get("alerts"), dict):
        raise RuntimeError("Shared Drive alert registry is invalid; refusing to scan.")

    rows = []
    now = datetime.now().astimezone().isoformat()
    for key, record in legacy["alerts"].items():
        if not isinstance(record, dict):
            continue
        status = record.get("status")
        if status not in {"sent", "reserved"}:
            continue
        old_bot = record.get("sent_by") or record.get("reserved_by") or "bot1"
        bot_id = old_bot if old_bot in {"bot1", "bot2", "bot3"} else "bot1"
        details = dict(record)
        details.pop("status", None)
        details.pop("sent_at", None)
        details.pop("reserved_at", None)
        details.pop("sent_by", None)
        details.pop("reserved_by", None)
        rows.append({
            "alert_key": key,
            "status": status,
            "bot_id": bot_id,
            "reserved_at": record.get("reserved_at") if status == "reserved" else None,
            "sent_at": record.get("sent_at") if status == "sent" else None,
            "details": details,
            "updated_at": record.get("sent_at") or record.get("reserved_at") or now,
        })

    for offset in range(0, len(rows), 250):
        supabase_request(
            "POST",
            "alert_registry?on_conflict=alert_key",
            json=rows[offset:offset + 250],
            headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
        )

    supabase_request(
        "POST",
        "registry_migrations?on_conflict=migration_key",
        json={"migration_key": REGISTRY_MIGRATION_KEY, "completed_at": now},
        headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )
    print(f"📦 Imported {len(rows):,} legacy shared alert records into Supabase.")


def initialize_central_registry():
    if STORAGE_BACKEND == "postgres":
        assert_storage_ready(BOT_ID)
        print("✅ PostgreSQL tracking state and imported Telegram registry are ready.")
        return
    supabase_import_legacy_registry()


def reserve_central_alert(alert_key):
    """Atomically reserve an alert through the configured database backend."""
    if STORAGE_BACKEND == "postgres":
        return postgres_reserve_alert(alert_key, BOT_ID, ttl_seconds=RESERVATION_TTL_SECONDS)
    token = str(uuid.uuid4())
    response = supabase_request(
        "POST",
        "rpc/reserve_alert",
        json={
            "p_alert_key": alert_key,
            "p_bot_id": BOT_ID,
            "p_token": token,
            "p_now": datetime.now().astimezone().isoformat(),
            "p_ttl_seconds": RESERVATION_TTL_SECONDS,
        },
    )
    reserved = response.json()
    if isinstance(reserved, list):
        reserved = bool(reserved and reserved[0])
    if reserved:
        return token
    return None


def finish_central_alert(alert_key, token, success):
    if STORAGE_BACKEND == "postgres":
        if not postgres_finish_alert(alert_key, BOT_ID, token, success):
            print("⚠️ PostgreSQL reservation changed before finalizing:", alert_key)
        return
    response = supabase_request(
        "POST",
        "rpc/finish_alert",
        json={
            "p_alert_key": alert_key,
            "p_bot_id": BOT_ID,
            "p_token": token,
            "p_success": bool(success),
            "p_now": datetime.now().astimezone().isoformat(),
        },
    )
    finalized = response.json()
    if isinstance(finalized, list):
        finalized = bool(finalized and finalized[0])
    if not finalized:
        print("⚠️ Supabase reservation changed before finalizing:", alert_key)

def send_telegram_alert_once(alert_key, title, asin, price, offer, image_url):
    token = reserve_central_alert(alert_key)
    if token is None:
        print("⏭️ Duplicate or already-reserved alert skipped:", asin)
        return None
    try:
        sent = send_telegram_alert(title, asin, price, offer, image_url)
    except Exception:
        finish_central_alert(alert_key, token, False)
        raise
    finish_central_alert(alert_key, token, sent)
    return sent


# ------------------------------------------------------------
# PAGE URL BUILDER
# ------------------------------------------------------------

def build_page_url(search_url, page_number):
    """
    Keep the original search URL intact and add/replace only page=N.
    Page 1 uses the original URL exactly.
    """

    if page_number <= 1:
        return search_url

    if re.search(r"([?&])page=\d+", search_url):
        return re.sub(
            r"([?&])page=\d+",
            lambda match: f"{match.group(1)}page={page_number}",
            search_url,
            count=1,
        )

    separator = "&" if "?" in search_url else "?"
    return f"{search_url}{separator}page={page_number}"


async def extract_total_page_count(page):
    """Read Amazon's result count and estimate the required page count."""
    texts = []

    for selector in [".s-result-count", "[data-component-type='s-result-info-bar']"]:
        try:
            locator = page.locator(selector).first
            if await locator.count():
                value = (await locator.inner_text()).strip()
                if value:
                    texts.append(value)
        except Exception:
            pass

    if not texts:
        try:
            texts.append((await page.locator("body").inner_text())[:8000])
        except Exception:
            pass

    return estimate_total_page_count(texts)


def estimate_total_page_count(texts):
    pattern = re.compile(
        r"\b[\d,]+\s*[-–]\s*[\d,]+\s+of\s+"
        r"(?:(?:over|more than)\s+)?([\d,]+)\s+results?\b",
        re.IGNORECASE,
    )

    for text in texts:
        match = pattern.search(text)
        if not match:
            continue

        total_results = parse_price(match.group(1))
        if total_results is not None and total_results > 0:
            page_count = int((int(total_results) + 47) // 48)
            return min(page_count, MAX_PAGES_PER_SEARCH)

    return None

# ------------------------------------------------------------
# PRICE HELPERS
# ------------------------------------------------------------

def parse_price(text):
    return parse_deal_price(text)


def extract_reference_price(card_text, current_price, explicit_reference=None):
    return parse_reference_price(card_text, current_price, explicit_reference)


def extract_amazon_displayed_discount(card_text):
    """Deprecated: displayed promo percentages are not product price drops."""
    return None


def extract_price_drop(card_text, current_price, reference_price):
    return classify_deals(
        current_price=current_price,
        reference_price=reference_price,
        card_text=card_text,
    )["price_drop"]


# ------------------------------------------------------------
# COUPON / TEXT OFFER PARSER
# ------------------------------------------------------------

def parse_offer(card_text, current_price, reference_price):
    deals = classify_deals(
        current_price=current_price,
        reference_price=reference_price,
        card_text=card_text,
    )
    return deals["coupon"] or deals["promotion"]


# ------------------------------------------------------------
# PRODUCT TITLE / PRICE / IMAGE
# ------------------------------------------------------------

async def extract_title(card, card_text):
    for selector in [
        "h2",
        "[data-cy='title-recipe']",
        ".a-size-base-plus",
        ".a-size-medium",
    ]:
        try:
            element = card.locator(selector).first
            if await element.count():
                title = (await element.inner_text()).strip()
                if len(title) > 8:
                    return title
        except Exception:
            pass

    ignored = re.compile(
        r"amazon.s choice|best seller|out of 5 stars|"
        r"bought in past month|free delivery|add to cart|"
        r"coupon|was:|sponsored|save \d+%|buy \d+ for",
        re.IGNORECASE,
    )

    for line in card_text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        line = re.sub(
            r"^(Amazon's Choice|Best Seller)\s*",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()

        if len(line) > 25 and not ignored.search(line):
            return line[:300]

    return "Title unavailable"


async def extract_price(card, card_text):
    element = card.locator(".a-price .a-offscreen").first

    if await element.count():
        value = (await element.inner_text()).strip()
        price = parse_price(value)
        if price is not None:
            return value, price

    current_text = re.split(
        r"\bWas\s*:?",
        card_text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]

    match = re.search(
        r"SAR\s*([\d,]+(?:\.\d{1,2})?)",
        current_text,
        re.IGNORECASE,
    )

    if match:
        value = f"SAR {match.group(1)}"
        return value, parse_price(value)

    return "Price unavailable", None


async def extract_image_url(card):
    images = card.locator("img.s-image")
    if await images.count() == 0:
        images = card.locator("img")

    for i in range(min(await images.count(), 3)):
        image = images.nth(i)

        for attribute in ("src", "data-src", "data-old-hires"):
            value = await image.get_attribute(attribute)
            if value and value.startswith("https://"):
                return value

        dynamic_images = await image.get_attribute(
            "data-a-dynamic-image"
        )

        if dynamic_images:
            try:
                image_map = json.loads(dynamic_images)
                for value in image_map:
                    if value.startswith("https://"):
                        return value
            except Exception:
                pass

    return None


# ------------------------------------------------------------
# TELEGRAM
# ------------------------------------------------------------

def build_telegram_caption(title, asin, price, offer):
    product_url = f"https://www.amazon.sa/dp/{asin}"
    safe_title = html.escape(str(title or "اسم المنتج غير متوفر")[:200])
    product_line = f"📝 <b>{safe_title}</b>\n"
    price_line = (
        f"💰 السعر الحالي: {price:.2f} SAR\n"
        if price is not None and price > 0
        else "💰 السعر الحالي: غير متوفر\n"
    )
    offer_type = str(offer.get("type") or "")
    discount = offer.get("discount_percent")

    if offer_type == "product_block_release":
        caption = "📉 <b>انفك الحجب المؤقت</b>\n" + product_line
        if offer.get("blocked_price") is not None:
            caption += f"🔒 السعر وقت الحجب: {offer['blocked_price']:.2f} SAR\n"
        caption += price_line + offer_payable_details(offer.get("applicable_offer"))
    elif offer_type == "price_drop_80":
        caption = (
            f"🎉 <b>خصم جديد {MIN_PRICE_DROP_PERCENT:.0f}% وأكثر</b>\n"
            + product_line
            + price_line
        )
        reference_price = offer.get("reference_price")
        if reference_price is not None:
            caption += f"🏷️ السعر السابق المعروض: {reference_price:.2f} SAR\n"
        caption += f"🏷️ خصم Amazon الحالي: {float(discount or 0):.2f}%\n"
    elif offer_type in {"you_pay_coupon", "cash_coupon", "percent_coupon"}:
        caption = (
            f"🎟️ <b>كوبون جديد {MIN_DISCOUNT_PERCENT:.0f}% وأكثر</b>\n"
            + product_line
            + price_line
            + f"🏷️ نسبة الكوبون: {float(discount or 0):.2f}%\n"
        )
    elif offer_type == "second_item_promotion":
        caption = (
            f"🎁 <b>وفر {float(discount or 0):.2f}% على المنتج الثاني</b>\n"
            + product_line
            + price_line
        )
    elif offer_type in {"bundle_offer", "quantity_price_offer", "free_items_promotion", "quantity_promotion", "quantity_cash_promotion"}:
        description = html.escape(str(offer.get("description") or "عرض كمية")[:120])
        caption = f"🎁 <b>{description}</b>\n" + product_line + price_line
        if discount is not None:
            caption += f"🏷️ نسبة الخصم على الإجمالي: {float(discount):.2f}%\n"
    else:
        description = html.escape(
            ("عرض لأعضاء برايم" if offer_type == "prime_price_promotion"
             else str(offer.get("description") or "عرض ترويجي"))[:120]
        )
        caption = f"🎁 <b>{description}</b>\n" + product_line + price_line
        details = reviewed_promotion_details(offer)
        if details:
            caption += details
        elif discount is not None:
            caption += f"🏷️ نسبة الخصم: {float(discount):.2f}%\n"

    caption += offer_payable_details(offer)
    caption += f'\n🔗 <a href="{html.escape(product_url, quote=True)}">رابط المنتج</a>'
    return caption


def send_telegram_alert(title, asin, price, offer, image_url):
    caption = build_telegram_caption(title, asin, price, offer)
    base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

    if image_url:
        try:
            response = requests.post(
                f"{base_url}/sendPhoto",
                json={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "message_thread_id": TELEGRAM_MESSAGE_THREAD_ID,
                    "photo": image_url,
                    "caption": caption,
                    "parse_mode": "HTML",
                    "reply_markup": product_keyboard(asin, price=price),
                },
                timeout=30,
            )
            result = response.json()

            if response.ok and result.get("ok"):
                return True

            print("⚠️ Telegram photo error:", result)

        except Exception as e:
            print("⚠️ Photo send error:", e)

    try:
        response = requests.post(
            f"{base_url}/sendMessage",
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "message_thread_id": TELEGRAM_MESSAGE_THREAD_ID,
                "text": caption,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
                "reply_markup": product_keyboard(asin, price=price),
            },
            timeout=30,
        )
        result = response.json()

        if response.ok and result.get("ok"):
            return True

        print("⚠️ Telegram message error:", result)
        return False

    except Exception as e:
        print("⚠️ Telegram request error:", e)
        return False


# ------------------------------------------------------------
# PROCESS PRODUCT
# ------------------------------------------------------------

product_locks = {}


CARD_SNAPSHOT_JS = r"""
elements => elements.map(element => {
    const titleElement = element.querySelector('h2')
        || element.querySelector('[data-cy="title-recipe"]')
        || element.querySelector('.a-size-base-plus')
        || element.querySelector('.a-size-medium');
    const priceElement = element.querySelector('.a-price:not([data-a-strike="true"]) .a-offscreen');
    const referencePriceElement = element.querySelector('[data-a-strike="true"] .a-offscreen');
    const imageElement = element.querySelector('img.s-image')
        || element.querySelector('img');
    let imageUrl = null;
    if (imageElement) {
        for (const attribute of ['data-old-hires', 'src', 'data-src']) {
            const value = imageElement.getAttribute(attribute);
            if (value && /^https?:\/\//i.test(value)) {
                imageUrl = value;
                break;
            }
        }
        if (!imageUrl) {
            const dynamicImages = imageElement.getAttribute('data-a-dynamic-image');
            if (dynamicImages) {
                try {
                    const parsed = JSON.parse(dynamicImages);
                    imageUrl = Object.keys(parsed).find(value => /^https?:\/\//i.test(value)) || null;
                } catch (_) {}
            }
        }
    }
    return {
        asin: element.getAttribute('data-asin'),
        text: element.innerText || '',
        title: titleElement ? titleElement.innerText : '',
        price_text: priceElement ? priceElement.innerText : '',
        reference_price_text: referencePriceElement ? referencePriceElement.innerText : '',
        promotion_links: Array.from(element.querySelectorAll('a[href*="/promotion/psp/"]'),
            link => ({ url: link.href, label: link.innerText })),
        image_url: imageUrl
    };
})
"""


def fallback_title_from_text(card_text):
    ignored = re.compile(
        r"amazon.s choice|best seller|out of 5 stars|"
        r"bought in past month|free delivery|add to cart|coupon|was:|sponsored",
        re.IGNORECASE,
    )
    for line in card_text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        line = re.sub(r"^(Amazon's Choice|Best Seller)\s*", "", line, flags=re.IGNORECASE).strip()
        if len(line) > 25 and not ignored.search(line):
            return line[:300]
    return "Title unavailable"


def fallback_price_from_text(card_text):
    current_text = re.split(r"\bWas\s*:", card_text, maxsplit=1, flags=re.IGNORECASE)[0]
    match = re.search(r"SAR\s*([\d,]+(?:\.\d{1,2})?)", current_text, re.IGNORECASE)
    if match:
        value = f"SAR {match.group(1)}"
        return value, parse_price(value)
    return "Price unavailable", None


async def process_card_locked(search_url, page_number, index, search_index, snapshot, metrics=None):
    card_text = snapshot.get("text", "")
    asin = snapshot.get("asin")
    if not asin:
        return False, False

    title = (snapshot.get("title") or "").strip()
    if len(title) <= 8:
        title = fallback_title_from_text(card_text)

    price_text = (snapshot.get("price_text") or "").strip()
    current_price = parse_price(price_text)
    regular_price_verified = current_price is not None
    if current_price is None:
        price_text, current_price = fallback_price_from_text(card_text)

    reference_price = extract_reference_price(
        card_text, current_price, snapshot.get("reference_price_text")
    )
    classified_deals = classify_deals(
        current_price=current_price,
        reference_price=reference_price,
        card_text=card_text,
        regular_price_verified=regular_price_verified,
    )
    record_unrecognized(asin, BOT_ID, classified_deals)
    if metrics is not None:
        classify_card_for_report(
            metrics, asin, classified_deals, MIN_DISCOUNT_PERCENT,
            MIN_PROMOTION_DISCOUNT_PERCENT, MIN_PRICE_DROP_PERCENT,
        )
    offer = select_qualifying_offer(
        classified_deals, MIN_DISCOUNT_PERCENT, MIN_PROMOTION_DISCOUNT_PERCENT
    )
    price_drop = classified_deals["price_drop"]
    product_url = f"https://www.amazon.sa/dp/{asin}"

    if VERBOSE_PRODUCT_LOGS:
        print(f"Search {search_index}, page {page_number}, product {index}: {title}")
        print("Price:", price_text)
        print("Link:", product_url)

    previous = tracking_data["products"].get(asin, {})
    previous_coupon_alert = previous.get("last_alert_signature")
    previous_80_alert = previous.get("last_price_drop_80_signature")
    image_url = snapshot.get("image_url") or previous.get("image_url")

    appearance = {
        "search_index": search_index,
        "search_url": search_url,
        "page": page_number,
        "seen_at": datetime.now().isoformat(),
    }
    appearances = list(previous.get("appearances", []))
    # Avoid storing the same search/page appearance more than once per run.
    if not any(
        item.get("search_url") == search_url
        and item.get("page") == page_number
        for item in appearances[-100:]
    ):
        appearances.append(appearance)
    appearances = appearances[-100:]

    record = {
        **previous,
        "asin": asin,
        "title": title,
        "url": product_url,
        "image_url": image_url,
        "current_price": current_price,
        "reference_price": reference_price,
        "price_text": price_text,
        "offer": offer,
        "price_drop": price_drop,
        "last_seen": datetime.now().isoformat(),
        "page_seen": page_number,
        "search_url": search_url,
        "appearances": appearances,
    }

    # Evaluate the temporary block before either alert path. While a product is
    # blocked, remember currently visible signatures so manual release never
    # replays a notification that appeared during the block.
    candidate_coupon_signature = None
    if offer and offer.get("discount_percent") is not None:
        offer_description_for_block = str(offer.get("description", "")).lower()
        coupon_type_for_block = (
            "coupon" in offer_description_for_block
            or offer.get("type") in {"you_pay_coupon", "cash_coupon", "percent_coupon"}
        )
        threshold_for_block = (
            MIN_DISCOUNT_PERCENT if coupon_type_for_block
            else MIN_PROMOTION_DISCOUNT_PERCENT
        )
        if offer["discount_percent"] >= threshold_for_block:
            candidate_coupon_signature = (
                f"{current_price}|{offer['type']}|{offer.get('pay_price')}|"
                f"{offer.get('saving')}|{offer.get('discount_percent')}|{offer.get('quantity')}"
            )

    candidate_price_drop_signature = None
    if price_drop and price_drop.get("discount_percent") is not None:
        if price_drop["discount_percent"] >= MIN_PRICE_DROP_PERCENT:
            candidate_price_drop_signature = f"{price_drop['discount_percent']:.2f}%"

    block_result = {"suppress_alert": False, "released": False}
    if STORAGE_BACKEND == "postgres" and (
        asin in ACTIVE_PRODUCT_BLOCKS
        or candidate_coupon_signature is not None
        or candidate_price_drop_signature is not None
    ):
        block_result = await asyncio.to_thread(
            check_product_block, asin, current_price
        )

    if block_result.get("released"):
        block = block_result["block"]
        if candidate_coupon_signature:
            RUN_COUPON_SIGNATURES.setdefault(asin, set()).add(candidate_coupon_signature)
            record["last_alert_signature"] = candidate_coupon_signature
        if candidate_price_drop_signature:
            RUN_PRICE_DROP_SIGNATURES.setdefault(asin, set()).add(candidate_price_drop_signature)
            record["last_price_drop_80_signature"] = candidate_price_drop_signature
        tracking_data["products"][asin] = record
        release_alert_key = (
            f"{asin}|temporary_block_release|"
            f"{block['created_at'].isoformat() if hasattr(block['created_at'], 'isoformat') else block['created_at']}"
        )
        release_offer = {
            "type": "product_block_release",
            "blocked_price": float(block["blocked_price"]),
            "resume_price": float(block["resume_price"]),
            "applicable_offer": offer or select_qualifying_offer(classified_deals, 0, 0),
        }
        try:
            release_sent = await asyncio.to_thread(
                send_telegram_alert_once,
                release_alert_key,
                title, asin, current_price or 0, release_offer, image_url,
            )
        except Exception as exc:
            print(f"⚠️ Temporary block release alert failed ({type(exc).__name__}).")
            release_sent = False

        if release_sent and metrics is not None:
            metrics["sent"]["block_release"] += 1
        if not release_sent:
            try:
                release_sent = await asyncio.to_thread(alert_was_sent, release_alert_key)
            except Exception:
                release_sent = False

        await asyncio.to_thread(
            finish_product_block_release,
            asin, block["created_at"], bool(release_sent),
        )
        if release_sent:
            message_chat_id = block.get("message_chat_id")
            message_id = block.get("message_id")
            if message_chat_id and message_id:
                await asyncio.to_thread(
                    edit_product_keyboard,
                    TELEGRAM_BOT_TOKEN, str(message_chat_id), int(message_id),
                    asin, "open", current_price,
                )
            print(f"✅ Temporary block released for {asin} at SAR {current_price:.2f}.")
        else:
            print(f"⚠️ Temporary block remains active for {asin}; release alert will retry.")
        return True, bool(release_sent)

    if block_result.get("suppress_alert"):
        if candidate_coupon_signature:
            RUN_COUPON_SIGNATURES.setdefault(asin, set()).add(candidate_coupon_signature)
            record["last_alert_signature"] = candidate_coupon_signature
        if candidate_price_drop_signature:
            RUN_PRICE_DROP_SIGNATURES.setdefault(asin, set()).add(candidate_price_drop_signature)
            record["last_price_drop_80_signature"] = candidate_price_drop_signature
        tracking_data["products"][asin] = record
        return True, False

    coupon_alert_sent = False
    price_drop_alert_sent = False
    if not offer:
        # Do not clear alert history from a single listing. The same ASIN may
        # appear in another search link with the coupon visible. Expiry is
        # determined once after the complete scan, below.
        pass
    else:
        if VERBOSE_PRODUCT_LOGS:
            print("Offer:", offer["description"])
        coupon_discount = offer.get("discount_percent")
        if coupon_discount is None:
            if VERBOSE_PRODUCT_LOGS:
                print("Offer saved; discount cannot be verified from the card.")
        else:
            offer_description = str(offer.get("description", "")).lower()
            is_coupon_offer = (
                "coupon" in offer_description
                or offer.get("type") in {"you_pay_coupon", "cash_coupon", "percent_coupon"}
            )
            offer_threshold = (
                MIN_DISCOUNT_PERCENT
                if is_coupon_offer
                else MIN_PROMOTION_DISCOUNT_PERCENT
            )
            if coupon_discount < offer_threshold:
                if VERBOSE_PRODUCT_LOGS:
                    offer_kind = "coupon" if is_coupon_offer else "promotion"
                    print(
                        f"{offer_kind.title()} discount: {coupon_discount:.2f}% "
                        f"(below {offer_threshold:.0f}%)."
                    )
            else:
                coupon_signature = (
                    f"{current_price}|{offer['type']}|{offer.get('pay_price')}|"
                    f"{offer.get('saving')}|{offer.get('discount_percent')}|{offer.get('quantity')}"
                )
                RUN_COUPON_SIGNATURES.setdefault(asin, set()).add(coupon_signature)
                if coupon_signature == previous_coupon_alert:
                    if VERBOSE_PRODUCT_LOGS:
                        print("Same coupon/offer already alerted.")
                elif TELEGRAM_READY:
                    offer_kind = "coupon" if is_coupon_offer else "promotion"
                    print(f"🔥 Qualifying {offer_kind} ({coupon_discount:.2f}%): Search {search_index}, page {page_number}, product {index}")
                    tracking_data["products"][asin] = record
                    sent = await asyncio.to_thread(
                        send_telegram_alert_once,
                        f"{asin}|coupon|{coupon_signature}",
                        title, asin, current_price or 0, offer, image_url
                    )
                    if sent:
                        record["last_alert_signature"] = coupon_signature
                        record["last_alert_at"] = datetime.now().isoformat()
                        coupon_alert_sent = True
                        if metrics is not None:
                            metrics["sent"][offer_kind] += 1
                        save_tracking()
                        print("✅ Coupon/offer alert sent:", product_url)
                    elif sent is None:
                        print("⏭️ Coupon/offer alert skipped because it was already sent or reserved.")
                    else:
                        print("⚠️ Coupon/offer alert could not be sent.")
                else:
                    print("Qualifying offer found, but Telegram is not configured.")

    price_drop_discount = price_drop.get("discount_percent") if price_drop else None
    if price_drop and price_drop_discount is not None and price_drop_discount >= MIN_PRICE_DROP_PERCENT:
        price_drop_signature = f"{price_drop_discount:.2f}%"
        RUN_PRICE_DROP_SIGNATURES.setdefault(asin, set()).add(price_drop_signature)
        if price_drop_signature == previous_80_alert:
            if VERBOSE_PRODUCT_LOGS:
                print("Same price-drop threshold already alerted.")
        elif TELEGRAM_READY:
            print(f"🚨 Price drop ({price_drop_discount:.2f}%): Search {search_index}, page {page_number}, product {index}")
            price_drop_alert = {**price_drop, "type": "price_drop_80"}
            tracking_data["products"][asin] = record
            sent = await asyncio.to_thread(
                send_telegram_alert_once,
                f"{asin}|price_drop_80|{price_drop_signature}",
                title, asin, current_price or 0, price_drop_alert, image_url
            )
            if sent:
                record["last_price_drop_80_signature"] = price_drop_signature
                record["last_price_drop_80_at"] = datetime.now().isoformat()
                price_drop_alert_sent = True
                if metrics is not None:
                    metrics["sent"]["price_drop"] += 1
                save_tracking()
                print("✅ Price-drop alert sent:", product_url)
            elif sent is None:
                print("⏭️ Price-drop alert skipped because it was already sent or reserved.")
            else:
                print("⚠️ Price-drop alert could not be sent.")
        else:
            print("Qualifying 80%+ price drop found, but Telegram is not configured.")
    # Do not clear an 80%+ alert from one listing. Another search result
    # for the same ASIN may still show the qualifying drop.

    tracking_data["products"][asin] = record
    return True, coupon_alert_sent or price_drop_alert_sent


async def process_card(snapshot, search_url, page_number, index, search_index, metrics):
    asin = snapshot.get("asin")
    if not asin:
        return None, False, False
    lock = product_locks.setdefault(asin, asyncio.Lock())
    async with lock:
        saved, alerted = await process_card_locked(
            search_url, page_number, index, search_index, snapshot, metrics
        )
    return asin, saved, alerted


# ------------------------------------------------------------
# SCAN ONE PAGE
# ------------------------------------------------------------

async def _scan_one_page(context, search_url, page_number, search_index, metrics, page_url_override=None, attempt_limit=None, fast_page=None):
    """Scan one page. A disabled Next button is strong end-of-results evidence.

    A 503, CAPTCHA, error page, or unconfirmed empty page is never treated as
    end-of-results. Such pages are retried and, if still unresolved, remain
    resumable on the next run.
    """
    page_url = page_url_override or build_page_url(search_url, page_number)
    page = None

    def empty_result(success, empty=False, end_confirmed=False, total_pages=None):
        return {
            "page_number": page_number,
            "success": success,
            "empty": empty,
            "end_confirmed": end_confirmed,
            "next_state": "unknown",
            "asins": set(),
            "total_pages": total_pages,
            "products_saved": 0,
            "alerts_sent": 0,
        }

    try:
        attempts = MAX_ATTEMPTS_PER_PAGE if attempt_limit is None else attempt_limit
        last_failure = "unconfirmed page"
        for attempt in range(1, attempts + 1):
            print(
                f"\nSearch {search_index}, page {page_number}, "
                f"attempt {attempt}/{attempts}"
            )
            print("URL:", page_url)

            try:
                fetched = None
                if fast_page is not None:
                    fetched = await fetch_search_page(fast_page, page_url)
                if fetched is not None:
                    status = fetched["status"]
                    title = fetched["title"]
                    title_lower = title.lower()
                    likely_error_title = any(marker in title_lower for marker in (
                        "نعتذر", "sorry", "robot check", "captcha",
                    ))
                    if status == 200 and not likely_error_title and not fetched["next_disabled"] and not any(
                        card["asin"] for card in fetched["cards"]
                    ):
                        # Some pages need client rendering before the result grid appears.
                        fetched = None

                if fetched is not None:
                    count = len(fetched["cards"])
                    body_text = fetched["body"]
                    next_state = fetched["next_state"]
                    next_href = fetched["next_href"]
                    next_disabled = fetched["next_disabled"]
                    next_exists = fetched["next_exists"]
                    final_url = fetched["url"]
                else:
                    if page is None:
                        page = await context.new_page()
                    cards = page.locator('[data-component-type="s-search-result"]')
                    response = await page.goto(
                        page_url,
                        wait_until="commit",
                        timeout=60000,
                    )
                    status = response.status if response else None
                    title = await page.title()
                    body_text = ""
                    title_lower = title.lower()
                    likely_error_title = (
                        "نعتذر" in title
                        or "sorry" in title_lower
                        or "robot check" in title_lower
                        or "captcha" in title_lower
                    )

                    if status != 200 or likely_error_title:
                        try:
                            body_text = (await page.locator("body").inner_text(timeout=2500))[:1500]
                        except Exception:
                            pass
                        count = 0
                    else:
                        try:
                            await cards.first.wait_for(timeout=9000)
                        except Exception:
                            pass
                        count = await cards.count()
                        try:
                            body_text = (await page.locator("body").inner_text(timeout=2500))[:5000]
                        except Exception:
                            body_text = ""

                    # Inspect Next only on a page that loaded without an HTTP error.
                    next_state = "unknown"
                    next_href = ""
                    next_disabled = False
                    next_exists = False
                    if status == 200 and not likely_error_title:
                        try:
                            next_button = page.locator(".s-pagination-next").first
                            if await next_button.count() > 0:
                                next_exists = True
                                next_class = (await next_button.get_attribute("class") or "").lower()
                                next_aria = (await next_button.get_attribute("aria-disabled") or "").lower()
                                next_href = (await next_button.get_attribute("href") or "").strip()
                                next_disabled = (
                                    "s-pagination-disabled" in next_class
                                    or next_aria == "true"
                                    or (not next_href and "s-pagination-disabled" in next_class)
                                )
                                next_state = "disabled" if next_disabled else ("enabled" if next_href else "unknown")
                        except Exception:
                            pass

                    final_url = page.url

                print("HTTP status:", status)
                print("Final URL:", final_url)
                print("Page title:", title)
                print("Product cards:", count)
                print("Next button:", next_state)

                body_lower = body_text.lower()
                is_amazon_error = (
                    "نعتذر" in body_text
                    or "sorry" in body_lower
                    or "robot check" in body_lower
                    or "captcha" in body_lower
                    or "automated access" in body_lower
                    or "request was throttled" in body_lower
                    or status in {403, 408, 425, 429, 503}
                    or (status is not None and status >= 500)
                )

                if status != 200:
                    last_failure = f"HTTP {status}"
                elif is_amazon_error or likely_error_title:
                    last_failure = "Amazon error page"
                else:
                    last_failure = "HTTP 200 without confirmed product results"

                if status == 200 and count > 0 and not is_amazon_error:
                    total_pages = None
                    if page_number == 1:
                        if fetched is not None:
                            total_pages = estimate_total_page_count([fetched["count_text"]])
                        else:
                            total_pages = await extract_total_page_count(page)
                    asins = set()
                    products_saved = 0
                    alerts_sent = 0

                    try:
                        card_snapshots = (
                            fetched["cards"] if fetched is not None
                            else await cards.evaluate_all(CARD_SNAPSHOT_JS)
                        )
                    except Exception as e:
                        raise RuntimeError(
                            f"Could not extract product cards: {type(e).__name__}: {e}"
                        ) from e

                    record_promotion_links(BOT_ID, card_snapshots)

                    async def process_page_product(index):
                        async with PRODUCT_SEMAPHORE:
                            try:
                                snapshot = card_snapshots[index - 1]
                                asin, saved, alerted = await process_card(
                                    snapshot, search_url, page_number, index, search_index, metrics
                                )
                                return asin, saved, alerted, None
                            except Exception as e:
                                return None, False, False, e

                    card_results = await asyncio.gather(
                        *[process_page_product(index) for index in range(1, count + 1)],
                        return_exceptions=True,
                    )

                    for index, product_result in enumerate(card_results, start=1):
                        if isinstance(product_result, Exception):
                            print(
                                f"⚠️ Product parse error on page {page_number}, "
                                f"product {index}: {type(product_result).__name__}: {product_result}"
                            )
                            continue

                        asin, saved, alerted, error = product_result
                        if error is not None:
                            print(
                                f"⚠️ Product parse error on page {page_number}, "
                                f"product {index}: {type(error).__name__}: {error}"
                            )
                            continue
                        if asin:
                            asins.add(asin)
                        if saved:
                            products_saved += 1
                        if alerted:
                            alerts_sent += 1

                    print(
                        f"Search {search_index}, page {page_number}: "
                        f"{count} cards, {products_saved} saved, {alerts_sent} alerts."
                    )
                    return {
                        "page_number": page_number,
                        "success": True,
                        "empty": False,
                        "end_confirmed": next_disabled,
                        "next_state": next_state,
                        "next_href": next_href,
                        "next_exists": next_exists,
                        "asins": asins,
                        "listing_asins": {str(card["asin"]) for card in card_snapshots if card.get("asin")},
                        "total_pages": total_pages,
                        "products_saved": products_saved,
                        "alerts_sent": alerts_sent,
                    }

                # An empty page is only terminal if Amazon clearly confirms it.
                explicit_no_results = any(marker in body_lower for marker in [
                    "no results for",
                    "did not match any products",
                    "no results found",
                    "there are no results",
                ])

                if status == 200 and count == 0 and not is_amazon_error:
                    if next_disabled or explicit_no_results:
                        print("Confirmed empty/end page; no product cards.")
                        result = empty_result(
                            success=True,
                            empty=True,
                            end_confirmed=True,
                            total_pages=0 if page_number == 1 else None,
                        )
                        result["next_state"] = next_state
                        return result

                    print(
                        "HTTP 200 but no product cards and no reliable end marker. "
                        "This is NOT considered end-of-results; retrying."
                    )
                else:
                    print("Amazon error or incomplete results; this is NOT end-of-results.")
                    if body_text:
                        print(body_text[:500])

            except Exception as e:
                last_failure = type(e).__name__
                print(f"Page load/extraction error: {type(e).__name__}: {e}")

            if attempt < attempts:
                delay = RETRY_DELAYS_SECONDS[
                    min(attempt - 1, len(RETRY_DELAYS_SECONDS) - 1)
                ]
                print(f"Retrying page after {delay} seconds...")
                await asyncio.sleep(delay)

        print(
            f"❌ Page {page_number} could not be confirmed after "
            f"{attempts} attempts ({last_failure})."
        )
        return {**empty_result(success=False), "failure_reason": last_failure}

    finally:
        if page is not None:
            await page.close()


# Global cap shared by all search URLs. The page worker acquires one slot
# for a full page scan, including retries and product parsing.
PAGE_SEMAPHORE = None
PRODUCT_SEMAPHORE = None


async def scan_one_page(context, search_url, page_number, search_index, page_url_override=None, attempt_limit=None, fast_page=None):
    metrics = new_page_metrics()
    try:
        if PAGE_SEMAPHORE is None:
            result = await _scan_one_page(context, search_url, page_number, search_index, metrics, page_url_override, attempt_limit, fast_page)
        else:
            async with PAGE_SEMAPHORE:
                result = await _scan_one_page(context, search_url, page_number, search_index, metrics, page_url_override, attempt_limit, fast_page)
    except Exception:
        report_page(search_index, search_url, page_number, {}, metrics)
        raise
    report_page(search_index, search_url, page_number, result, metrics)
    return result


def report_page(search_index, search_url, page_number, result, metrics):
    record_event(
        BOT_ID, search_index, search_url, kind="page", page=page_number,
        success=result.get("success", False), products=sorted(result.get("asins", ())),
        found={kind: sorted(asins) for kind, asins in metrics["found"].items()},
        sent=metrics["sent"], unknown=sorted(metrics["unknown"]),
    )

# ------------------------------------------------------------
# SCAN PAGES FOR ONE SEARCH IN SMALL PARALLEL BATCHES
# ------------------------------------------------------------

async def scan_one_search(context, search_url, search_index, fast_page=None):
    """Scan each search in bounded page batches and checkpoint in page order."""
    # Start every new run from page 1 instead of resuming an old cursor.
    record_event(BOT_ID, search_index, search_url, kind="start")
    page_number = 1
    print(f"Starting search {search_index} at page 1 (fresh scan).")

    pages_scanned = 0
    products_saved = 0
    alerts_sent = 0
    seen_asins = set()
    reported_total_pages = None
    repeated_pages = RepeatedPages()
    previous_next_url = None
    fast_options = {"fast_page": fast_page} if fast_page is not None else {}

    while page_number <= MAX_PAGES_PER_SEARCH:
        batch_end = min(
            page_number + PAGE_WORKERS_PER_SEARCH - 1,
            MAX_PAGES_PER_SEARCH,
        )
        batch_pages = list(range(page_number, batch_end + 1))
        print(
            f"Search {search_index}: scanning pages {page_number}-{batch_end} "
            f"with up to {PAGE_WORKERS_PER_SEARCH} page workers."
        )
        batch_results = await asyncio.gather(
            *[
                scan_one_page(context, search_url, number, search_index,
                              page_url_override=previous_next_url if number == page_number else None,
                              **fast_options)
                for number in batch_pages
            ],
            return_exceptions=True,
        )

        stop_search = False
        for number, result in zip(batch_pages, batch_results):
            listing_asins = result.get("listing_asins", result.get("asins", set())) if isinstance(result, dict) else set()
            failed_page = isinstance(result, Exception) or not result.get("success")
            used_next_url = previous_next_url if number == page_number else None
            if previous_next_url and previous_next_url != used_next_url and (
                failed_page or repeated_pages.repeated(listing_asins)
            ):
                print(f"Search {search_index}: retrying page {number} using Amazon's Next link.")
                try:
                    result = await scan_one_page(
                        context, search_url, number, search_index,
                        page_url_override=previous_next_url, **fast_options
                    )
                except Exception as error:
                    result = error
                listing_asins = result.get("listing_asins", result.get("asins", set())) if isinstance(result, dict) else set()

            if isinstance(result, Exception) or not result.get("success"):
                reason = (type(result).__name__ if isinstance(result, Exception)
                          else result.get("failure_reason", "unconfirmed page"))
                tracking_data["scan_state"][search_url] = {
                    "next_page": number,
                    "total_pages": reported_total_pages,
                    "completed": False,
                    "end_reason": "failed",
                    "failure_reason": reason,
                    "deferred_next_url": previous_next_url,
                    "last_error_at": datetime.now().isoformat(),
                }
                save_tracking()
                print(f"Search {search_index}: deferring page {number} ({reason}) to the end of the scan.")
                stop_search = True
                break

            pages_scanned += 1
            products_saved += result.get("products_saved", 0)
            alerts_sent += result.get("alerts_sent", 0)
            if result.get("total_pages") is not None:
                reported_total_pages = result["total_pages"]
                print(
                    f"Amazon result-count estimate: {reported_total_pages} page(s). "
                    "Actual end detection uses the Next button / confirmed empty page."
                )
            seen_asins.update(result.get("asins", set()))
            previous_next_url = next_page_url(search_url, result.get("next_href"), number + 1)
            if repeated_pages.observe(listing_asins):
                tracking_data["scan_state"][search_url] = {
                    "next_page": number,
                    "total_pages": reported_total_pages,
                    "completed": False,
                    "end_reason": "REPEATED_RESULT_PAGES",
                    "last_error_at": datetime.now().isoformat(),
                }
                save_tracking()
                print(f"Search {search_index}: three repeated result pages; stopping this link for this run.")
                stop_search = True
                break

            if result.get("end_confirmed"):
                tracking_data["scan_state"][search_url] = {
                    "next_page": None,
                    "total_pages": number,
                    "completed": True,
                    "end_reason": "AMAZON_NEXT_DISABLED",
                    "completed_at": datetime.now().isoformat(),
                }
                save_tracking()
                print(
                    f"🏁 Search {search_index}: Amazon's Next button is disabled "
                    f"on page {number}. Search completed."
                )
                stop_search = True
                break

            if result.get("empty"):
                tracking_data["scan_state"][search_url] = {
                    "next_page": None,
                    "total_pages": number - 1,
                    "completed": True,
                    "end_reason": "CONFIRMED_EMPTY_END_PAGE",
                    "completed_at": datetime.now().isoformat(),
                }
                save_tracking()
                print(
                    f"🏁 Search {search_index}: confirmed end at page {number}."
                )
                stop_search = True
                break

        if stop_search:
            break

        page_number = batch_end + 1
        tracking_data["scan_state"][search_url] = {
            "next_page": page_number,
            "total_pages": reported_total_pages,
            "completed": False,
        }
        save_tracking()
        await asyncio.sleep(1.5)

    else:
        tracking_data["scan_state"][search_url] = {
            "next_page": None,
            "total_pages": MAX_PAGES_PER_SEARCH,
            "completed": False,
            "end_reason": "MAX_PAGES_SAFETY_CAP",
            "completed_at": datetime.now().isoformat(),
        }
        save_tracking()
        print(
            f"⚠️ Search {search_index}: reached safety cap "
            f"{MAX_PAGES_PER_SEARCH}; stopped to avoid unbounded scanning."
        )

    print(
        f"Search {search_index} totals — pages: {pages_scanned}, "
        f"products saved/updated: {products_saved}, alerts: {alerts_sent}, "
        f"unique ASINs seen this run: {len(seen_asins)}"
    )
    status = tracking_data["scan_state"].get(search_url, {}).get("end_reason", "failed")
    record_event(BOT_ID, search_index, search_url, kind="finish", status=status)
    return pages_scanned, products_saved, alerts_sent


# ------------------------------------------------------------
# SCAN ALL SEARCH LINKS
# ------------------------------------------------------------

async def scan_all_searches():
    for search_index, search_url in enumerate(SEARCH_URLS, start=1):
        record_event(BOT_ID, search_index, search_url, kind="registered")
    if not SEARCH_URLS:
        print("⚠️ Add at least one Amazon search URL.")
        return

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )

        context = await browser.new_context(
            locale="en-US",
            timezone_id="Asia/Riyadh",
            viewport={
                "width": 1920,
                "height": 1080,
            },
            extra_http_headers={
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

        async def block_heavy_assets(route):
            if route.request.resource_type in {"image", "font", "media"}:
                await route.abort()
            else:
                await route.continue_()

        await context.route("**/*", block_heavy_assets)

        total_pages = 0
        total_products = 0
        total_alerts = 0

        try:
            fast_page = None
            print("Opening Amazon home...")
            home_page = await context.new_page()

            try:
                home_response = await home_page.goto(
                    HOME_URL,
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                print(
                    "Home status:",
                    home_response.status if home_response else None,
                )
                if os.environ.get("AMAZON_FAST_FETCH", "true").lower() == "true" and home_response and home_response.ok:
                    fast_page = home_page
            finally:
                if fast_page is None:
                    await home_page.close()

            # Keep a bounded pool of searches so page-1 requests from all
            # URLs do not queue ahead of later pages from active searches.
            global PAGE_SEMAPHORE, PRODUCT_SEMAPHORE
            PAGE_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_PAGES)
            PRODUCT_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_PRODUCTS)

            for search_index, search_url in enumerate(SEARCH_URLS, start=1):
                print("\n" + "=" * 60)
                print(f"SEARCH {search_index}/{len(SEARCH_URLS)}")
                print(search_url)
                print("Global concurrent page limit:", MAX_CONCURRENT_PAGES)
                print("Attempts per page:", MAX_ATTEMPTS_PER_PAGE)
                print("=" * 60)

            search_results = [None] * len(SEARCH_URLS)
            search_queue = asyncio.Queue()

            scan_states = tracking_data["scan_state"]
            previous_durations = tracking_data.get("search_duration_seconds", {})
            durations = {url: previous_durations[url] for url in SEARCH_URLS if url in previous_durations}
            tracking_data["search_duration_seconds"] = durations
            for job in prioritized_searches(SEARCH_URLS, durations, scan_states):
                search_queue.put_nowait(job)

            worker_count = min(MAX_CONCURRENT_PAGES, len(SEARCH_URLS))
            for _ in range(worker_count):
                search_queue.put_nowait(None)

            async def search_worker():
                while True:
                    job = await search_queue.get()
                    try:
                        if job is None:
                            return

                        queue_index, queue_url = job
                        search_index = queue_index + 1

                        started = time.monotonic()
                        try:
                            search_results[queue_index] = await scan_one_search(
                                context,
                                queue_url,
                                search_index,
                                fast_page=fast_page,
                            )
                            elapsed = time.monotonic() - started
                            prior = durations.get(queue_url)
                            durations[queue_url] = (prior + elapsed) / 2 if isinstance(prior, (int, float)) and prior > 0 else elapsed
                        except Exception as e:
                            search_results[queue_index] = e
                            record_event(BOT_ID, search_index, queue_url, kind="finish", status="failed")
                    finally:
                        search_queue.task_done()

            workers = [
                asyncio.create_task(search_worker())
                for _ in range(worker_count)
            ]

            await search_queue.join()
            await asyncio.gather(*workers)
            for search_index, result in enumerate(search_results, start=1):
                if isinstance(result, Exception):
                    print(
                        f"⚠️ Search {search_index} failed: "
                        f"{type(result).__name__}: {result}"
                    )
                    continue

                pages, products, alerts = result
                search_url = SEARCH_URLS[search_index - 1]
                recovered = await retry_failed_page(
                    scan_one_page, context, search_url, search_index, scan_states.get(search_url, {})
                )
                if recovered is not None:
                    status, extra_pages, extra_products, extra_alerts = recovered
                    record_event(BOT_ID, search_index, search_url, kind="finish", status=status)
                    save_tracking()
                    pages += extra_pages
                    products += extra_products
                    alerts += extra_alerts
                total_pages += pages
                total_products += products
                total_alerts += alerts

            print("\n" + "=" * 60)
            print("Search links scanned:", len(SEARCH_URLS))
            print("Pages scanned this run:", total_pages)
            print("Product appearances saved:", total_products)
            print("Telegram alerts sent:", total_alerts)

            # Only a fully successful scan can confirm that a previous offer
            # has ended. Failed/incomplete searches must preserve alert state.
            all_searches_complete = (
                all(not isinstance(result, Exception) for result in search_results)
                and all(
                    tracking_data["scan_state"].get(url, {}).get("completed", False)
                    for url in SEARCH_URLS
                )
            )
            if all_searches_complete:
                cleared_alert_states = 0
                for asin, record in tracking_data["products"].items():
                    coupon_signature = record.get("last_alert_signature")
                    if (
                        coupon_signature
                        and coupon_signature not in RUN_COUPON_SIGNATURES.get(asin, set())
                    ):
                        record.pop("last_alert_signature", None)
                        record.pop("last_alert_at", None)
                        cleared_alert_states += 1

                    price_signature = record.get("last_price_drop_80_signature")
                    if (
                        price_signature
                        and price_signature not in RUN_PRICE_DROP_SIGNATURES.get(asin, set())
                    ):
                        record.pop("last_price_drop_80_signature", None)
                        record.pop("last_price_drop_80_at", None)
                        cleared_alert_states += 1

                if cleared_alert_states:
                    save_tracking()
                print("Expired alert states cleared after complete scan:", cleared_alert_states)
            else:
                print("Incomplete scan; preserving all previous alert history.")

            # Final flush keeps the latest local checkpoint even if the scan failed partially.
            save_tracking(force=True)
            print("Tracking file:", TRACKING_FILE)
            if total_pages == 0:
                raise RuntimeError(
                    "No Amazon pages were successfully scanned; treating this run as failed."
                )
            print("=" * 60)

        finally:
            try:
                await context.close()
            except Exception:
                pass

            try:
                await browser.close()
            except Exception:
                pass


initialize_central_registry()

async def run_worker():
    continuous = os.environ.get("CONTINUOUS_MODE", "false").lower() == "true"
    window_seconds = int(os.environ.get("WORKER_WINDOW_MINUTES", "345")) * 60
    deadline = time.monotonic() + window_seconds
    while True:
        try:
            await scan_all_searches()
        except Exception as exc:
            print(f"Scan failed: {type(exc).__name__}: {exc}")
            if not continuous:
                raise
        if not continuous or time.monotonic() + 600 >= deadline:
            break
        print("Waiting 10 minutes after this scan finished.")
        await asyncio.sleep(600)

if __name__ == "__main__":
    asyncio.run(run_worker())
