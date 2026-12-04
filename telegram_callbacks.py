"""Handle Telegram commands and inline buttons for the three coupon scanners.

Multiple workflows can share a token. A PostgreSQL lock lets one listener
at a time receive updates and commit the shared offset.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import signal
import time
from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
from typing import Any

import requests

from postgres_storage import (
    _connect,
    assert_product_blocks_ready,
    clear_released_product_blocks,
    create_or_get_product_block,
    get_latest_known_product_price,
    get_product_block,
    get_telegram_update_offset,
    remove_product_block,
    recover_pending_product_blocks,
    save_telegram_update_offset,
)
from telegram_product_buttons import edit_product_keyboard

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
API = f"https://api.telegram.org/bot{TOKEN}"
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
STOP = False
ACKED_CALLBACKS: set[str] = set()
HTTP = requests.Session()
HELP_TEXT = (
    "🛍 <b>دليل بوت عروض أمازون</b>\n\n"
    "⌨️ <b>الأوامر</b>\n"
    "/start — فتح الدليل\n"
    "/help — عرض الأوامر والأزرار\n\n"
    "🔘 <b>أزرار المنتج</b>\n"
    "⏳ حجب مؤقت — يكتم التنبيهات لين ينخفض السعر 5٪ من سعر الحجب\n"
    "⚙️ تعديل ← ✅ فك الحجب — يرجّع التنبيهات\n"
    "↩️ رجوع — يرجّعك لأزرار المنتج\n\n"
    "🔔 <b>التنبيهات</b>\n"
    "انخفاض سعر، كوبون، عرض، وفك حجب تلقائي\n"
    "📋 ملخص روابط العروض بعد الفحص"
)


def stop_listener(_signum: int, _frame: Any) -> None:
    global STOP
    STOP = True


def telegram_call(method: str, payload: dict[str, Any], timeout: int = 20) -> dict[str, Any]:
    try:
        response = HTTP.post(f"{API}/{method}", json=payload, timeout=timeout)
        result = response.json()
    except Exception as exc:
        raise RuntimeError(f"Telegram {method} request failed ({type(exc).__name__}).") from None
    if not response.ok or not result.get("ok"):
        description = str(result.get("description", "Telegram API error"))[:180]
        raise RuntimeError(f"Telegram {method} failed: {description}")
    return result


def answer(callback_id: str, text: str, show_alert: bool = False) -> None:
    try:
        telegram_call(
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text[:180], "show_alert": show_alert},
            timeout=5,
        )
    except Exception as exc:
        if "query is too old" in str(exc).lower():
            print("Telegram callback acknowledgment expired; continuing the button action.")
        else:
            print(exc)


@lru_cache(maxsize=1)
def bot_username() -> str:
    return str(telegram_call("getMe", {})["result"]["username"]).casefold()


def handle_message(message: dict[str, Any]) -> None:
    chat = message.get("chat") or {}
    if str(chat.get("id", "")) != CHAT_ID:
        return
    fields = str(message.get("text") or "").split(maxsplit=1)
    if not fields:
        return
    command, _, target = fields[0].partition("@")
    if command not in {"/help", "/start"} or (target and target.casefold() != bot_username()):
        return
    payload = {"chat_id": chat["id"], "text": HELP_TEXT, "parse_mode": "HTML"}
    if message.get("is_topic_message") and message.get("message_thread_id") is not None:
        payload["message_thread_id"] = message["message_thread_id"]
    telegram_call("sendMessage", payload)


def price_from_message(message: dict[str, Any]) -> float | None:
    text = str(message.get("caption") or message.get("text") or "")
    patterns = (
        r"السعر الحالي\s*:\s*(?:SAR\s*)?([\d,]+(?:\.\d{1,2})?)(?:\s*(?:SAR|ريال))?",
        r"\bNow\s*:\s*SAR\s*([\d,]+(?:\.\d{1,2})?)",
        r"\bListed price\s*:\s*SAR\s*([\d,]+(?:\.\d{1,2})?)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            try:
                price = float(match.group(1).replace(",", ""))
            except ValueError:
                continue
            if math.isfinite(price) and price > 0:
                return price
    return None


def edit_markup(message: dict[str, Any], asin: str, state: str, price: float | None = None) -> bool:
    chat = message.get("chat") or {}
    message_id = message.get("message_id")
    if message_id is None or chat.get("id") is None:
        return False
    ok = edit_product_keyboard(TOKEN, str(chat["id"]), int(message_id), asin, state, price)
    if not ok:
        print("Telegram button markup update failed for", asin)
    return ok


def handle_callback(callback: dict[str, Any]) -> None:
    callback_id = callback.get("id")
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    user = callback.get("from") or {}
    raw = str(callback.get("data") or "")
    parts = raw.split(":")
    if not callback_id:
        return
    if str(chat.get("id", "")) != CHAT_ID:
        answer(callback_id, "هذا الزر غير مخصص لهذه المحادثة.", True)
        return
    if len(parts) not in {3, 4} or parts[0] != "pb" or not ASIN_RE.fullmatch(parts[2]):
        answer(callback_id, "بيانات الزر غير صالحة.", True)
        return

    action, asin = parts[1], parts[2]
    payload_price: float | None = None
    if len(parts) == 4:
        try:
            payload_price = float(parts[3])
        except ValueError:
            answer(callback_id, "السعر المرفق بالزر غير صالح.", True)
            return
        if not math.isfinite(payload_price) or payload_price <= 0:
            answer(callback_id, "السعر المرفق بالزر غير صالح.", True)
            return

    if action not in {"block", "edit", "unblock", "back", "noop"}:
        answer(callback_id, "الإجراء غير صالح.", True)
        return

    if action == "noop":
        answer(callback_id, "المنتج محجوب بالفعل.")
        return

    # Close Telegram's spinner once, before database or network work. A failed
    # DB attempt is retried with the same update ID, so don't re-answer it.
    if callback_id not in ACKED_CALLBACKS:
        answer(callback_id, "جارٍ تنفيذ طلبك…")
        ACKED_CALLBACKS.add(callback_id)

    if action == "block":
        # New alerts carry their observed price in the callback data, avoiding
        # decompression of all three large state snapshots on every tap.
        price = payload_price or price_from_message(message)
        if price is None:
            # Final fallback for older messages that don't contain a parseable price.
            price = get_latest_known_product_price(asin)
        if price is None:
            print(f"Cannot block {asin}: no price in alert or saved product state.")
            return
        block = create_or_get_product_block(
            asin=asin,
            blocked_price=price,
            updated_by=str(user.get("id", "unknown")),
            message_chat_id=str(chat["id"]),
            message_id=int(message["message_id"]),
        )
        active_price = float(block["blocked_price"])
        if block["status"] == "active":
            edit_markup(message, asin, "blocked", active_price)
            print(f"Temporary product block created/confirmed for {asin}.")
        else:
            edit_markup(message, asin, "open", active_price)
        return

    block = get_product_block(asin)
    remembered_price = (
        float(block["blocked_price"])
        if block and block.get("blocked_price") is not None
        else payload_price
    )
    if action == "edit":
        if block is None:
            edit_markup(message, asin, "open", remembered_price)
        elif block["status"] == "active":
            edit_markup(message, asin, "edit", remembered_price)
        else:
            edit_markup(message, asin, "blocked", remembered_price)
        return

    if action == "unblock":
        removed = remove_product_block(asin)
        edit_markup(message, asin, "open", remembered_price)
        if removed:
            print(f"Temporary product block manually removed for {asin}.")
        return

    if action == "back":
        edit_markup(message, asin, "blocked" if block else "open", remembered_price)
        return


@contextmanager
def callback_polling_slot():
    """Hold an advisory transaction lock throughout polling and offset updates."""
    lock_id = int.from_bytes(sha256(TOKEN.encode("utf-8")).digest()[:8], "big", signed=True)
    with _connect() as connection:
        row = connection.execute("SELECT pg_try_advisory_xact_lock(%s) AS acquired", (lock_id,)).fetchone()
        yield row["acquired"]


def poll_callbacks(poll_seconds: int) -> None:
    offset = get_telegram_update_offset()
    result = telegram_call(
        "getUpdates",
        {
            "offset": offset,
            "timeout": poll_seconds,
            "allowed_updates": ["callback_query", "message"],
        },
        timeout=poll_seconds + 10,
    )
    for update in result.get("result", []):
        if STOP:
            break
        try:
            callback = update.get("callback_query")
            message = update.get("message")
            if isinstance(callback, dict):
                handle_callback(callback)
            elif isinstance(message, dict):
                handle_message(message)
            next_offset = max(offset, int(update.get("update_id", offset)) + 1)
            # Commit the offset only after handling the update.
            # If PostgreSQL is temporarily unavailable, Telegram will
            # redeliver this update and the idempotent DB action retries.
            save_telegram_update_offset(next_offset)
            offset = next_offset
            if isinstance(callback, dict):
                callback_id = str(callback.get("id") or "")
                ACKED_CALLBACKS.discard(callback_id)
        except Exception as exc:
            print(f"Could not apply Telegram callback/update ({type(exc).__name__}); keeping it queued for retry.")
            time.sleep(3)
            break


def main() -> None:
    global STOP
    parser = argparse.ArgumentParser()
    parser.add_argument("--cleanup-released", action="store_true")
    parser.add_argument("--poll-seconds", type=int, choices=range(1, 21), default=20)
    args = parser.parse_args()

    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram token/chat ID are missing.")
    assert_product_blocks_ready()

    if args.cleanup_released:
        removed = clear_released_product_blocks()
        print(f"Cleared {removed} auto-released product block(s) after scanner completion.")
        return

    signal.signal(signal.SIGTERM, stop_listener)
    signal.signal(signal.SIGINT, stop_listener)
    recovered_pending = False
    print("Telegram product-block callback listener started.")

    while not STOP:
        try:
            with callback_polling_slot() as acquired:
                if acquired:
                    if not recovered_pending:
                        recovered = recover_pending_product_blocks()
                        if recovered:
                            print(f"Recovered {recovered} unfinished automatic release(s).")
                        recovered_pending = True
                    poll_callbacks(args.poll_seconds)
            if not acquired and not STOP:
                time.sleep(2)
        except Exception as exc:
            if not STOP:
                message = str(exc).lower()
                if "webhook" in message or "conflict" in message:
                    raise
                print(f"Telegram callback polling failed ({type(exc).__name__}); retrying shortly.")
                time.sleep(5)

    print("Telegram product-block callback listener stopped.")


if __name__ == "__main__":
    main()
