"""Persistent, priority-ordered Telegram delivery for the experimental scanners."""

from __future__ import annotations

import argparse
import json
import math
import os
import time
import uuid
from collections import Counter
from contextlib import nullcontext, suppress
from datetime import datetime, timezone
from pathlib import Path

from retry_policy import MAX_ATTEMPTS, RETRY_DELAYS_SECONDS

PREFIX = "fast-test|"
TELEGRAM_SENDER_ID = "fast-test-telegram"
SHARED_RESERVATION_SECONDS = 1800
MIN_INTERVAL = 5
DRAIN_SECONDS = 600
POLL_INTERVAL = 3
CLAIM_RECHECK_SECONDS = 15


def shared_alert_key(queue_key):
    """Return the key used by the original scanners for this product alert."""
    if not queue_key.startswith(PREFIX):
        raise ValueError("Experimental queue key is missing its prefix.")
    key = queue_key.removeprefix(PREFIX)
    return None if key.startswith("digest|") else key


def enqueue(key, *, priority, text, image_url=None, keyboard=None, source=None, transaction=None):
    from postgres_storage import _connect

    if not math.isfinite(priority) or not -1 <= priority <= 100:
        raise ValueError("Telegram priority must be a finite percentage or -1 for a digest.")
    payload = json.dumps({
        "delivery": "pending",
        "priority": priority,
        "text": text,
        "image_url": image_url,
        "keyboard": keyboard,
        "source": source,
    }, ensure_ascii=False, allow_nan=False)
    queue_key = PREFIX + key
    with (_connect() if transaction is None else nullcontext(transaction)) as connection:
        result = connection.execute(
            """
            INSERT INTO public.alert_registry
                (alert_key, status, bot_id, reserved_at, details, updated_at)
            SELECT %s, 'reserved', %s, now(), %s::jsonb, now()
            WHERE NOT EXISTS (
                SELECT 1 FROM public.alert_registry
                WHERE alert_key = %s AND status = 'sent'
            )
            ON CONFLICT (alert_key) DO UPDATE
            SET details = EXCLUDED.details, updated_at = now()
            WHERE alert_registry.status = 'reserved'
              AND NOT (alert_registry.details ? 'delivery')
              AND alert_registry.reserved_at < now() - interval '30 minutes'
            RETURNING alert_key
            """,
            (queue_key, TELEGRAM_SENDER_ID, payload, shared_alert_key(queue_key)),
        ).fetchone()
    return result is not None


def enqueue_product(keys, **payload):
    """Reserve the product's offer keys together, leaving only one sendable row."""
    from postgres_storage import _connect

    with _connect() as connection:
        asin = keys[0].split("|", 1)[0]
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (PREFIX + asin,))
        existing = connection.execute(
            """SELECT alert_key FROM public.alert_registry
               WHERE alert_key = ANY(%s) AND (status = 'sent' OR details ? 'delivery')""",
            (list(keys) + [PREFIX + key for key in keys],),
        ).fetchall()
        seen = {row["alert_key"].removeprefix(PREFIX) for row in existing}
        fresh = [key for key in keys if key not in seen]
        if not fresh:
            return False
        primary = fresh[0]
        if not enqueue(primary, transaction=connection, **payload):
            return False
        for key in fresh[1:]:
            connection.execute(
                """INSERT INTO public.alert_registry
                   (alert_key, status, bot_id, reserved_at, details, updated_at)
                   VALUES (%s, 'reserved', %s, now(), %s::jsonb, now())""",
                (PREFIX + key, TELEGRAM_SENDER_ID,
                 json.dumps({"delivery": "grouped", "batch": PREFIX + primary})),
            )
        return True


def enqueue_page_digest(codes, render, *, category="quantity", attach=None):
    """Claim each page once, atomically with all parts of its grouped message."""
    from postgres_storage import _connect

    if not codes:
        return set()
    batch = f"digest|pages|{uuid.uuid4()}"
    claimed = set()
    with _connect() as connection:
        # Share the photo sender's campaign identity. These are membership
        # records, never pending messages. Sorted keys avoid lock inversion.
        for code in sorted(codes):
            row = connection.execute(
                """
                INSERT INTO public.alert_registry
                    (alert_key, status, bot_id, reserved_at, details, updated_at)
                VALUES (%s, 'reserved', %s, now(), %s::jsonb, now())
                ON CONFLICT (alert_key) DO NOTHING RETURNING alert_key
                """,
                (PREFIX + "digest|" + category + "|" + code, TELEGRAM_SENDER_ID,
                 json.dumps({"delivery": "grouped", "batch": PREFIX + batch})),
            ).fetchone()
            if row:
                claimed.add(code)
        if claimed:
            remaining = attach(connection, claimed) if attach else claimed
            messages = render(remaining) if remaining else []
            if remaining and not messages:
                raise ValueError("No digest rendered for claimed promotion pages.")
            for index, message in enumerate(messages, start=1):
                if not enqueue(f"{batch}|{index}", priority=-1, text=message, transaction=connection):
                    raise RuntimeError("Could not queue the full promotion digest.")
    return claimed


def enqueue_digest(messages):
    for index, message in enumerate(messages, start=1):
        key = f"digest|{os.environ['GITHUB_RUN_ID']}|{index}"
        enqueue(key, priority=-1, text=message)


def suppress_legacy_quantity_notices():
    """Retire pending per-product notices created before campaign grouping."""
    from postgres_storage import _connect

    with _connect() as connection:
        return connection.execute(
            """
            UPDATE public.alert_registry
            SET details = details || '{"delivery":"suppressed","reason":"campaign_grouping"}'::jsonb,
                updated_at = now()
            WHERE status = 'reserved' AND details->>'delivery' = 'pending'
              AND alert_key LIKE %s AND (
                  split_part(alert_key, '|', 3) = 'quantity_notice'
                  OR (split_part(alert_key, '|', 3) = 'coupon'
                      AND split_part(alert_key, '|', 5) IN (
                          'quantity_cash_promotion', 'quantity_price_offer', 'free_items_promotion',
                          'quantity_promotion', 'bundle_offer', 'second_item_promotion',
                          'partial_quantity_promotion', 'capped_quantity_promotion', 'quantity_tier_promotion'
                      ) AND split_part(alert_key, '|', 9) ~ '^[0-9]+$'
                      AND split_part(alert_key, '|', 9) <> '1')
              )
            """,
            (PREFIX + "%",),
        ).rowcount


def pending_messages():
    from postgres_storage import _connect

    with _connect() as connection:
        return connection.execute(
            """
            SELECT alert_key, details FROM public.alert_registry
            WHERE alert_key LIKE %s
              AND status = 'reserved' AND details->>'delivery' = 'pending'
            ORDER BY reserved_at, alert_key
            """,
            (PREFIX + "%",),
        ).fetchall()


def recover_stale_deliveries():
    from postgres_storage import _connect

    with _connect() as connection:
        recovered = connection.execute(
            """
            UPDATE public.alert_registry
            SET details = details || '{"delivery":"uncertain","reason":"interrupted_sender"}'::jsonb,
                updated_at = now()
            WHERE alert_key LIKE %s AND status = 'reserved' AND details->>'delivery' = 'sending'
                AND updated_at <= now() - make_interval(secs => %s)
            """,
            (PREFIX + "%", SHARED_RESERVATION_SECONDS),
        ).rowcount
    if recovered:
        print(f"::warning title=Telegram delivery needs review::{recovered} interrupted deliveries marked uncertain.", flush=True)
    return recovered


def queue_status():
    from postgres_storage import _connect

    with _connect() as connection:
        rows = connection.execute(
            """
            SELECT details->>'delivery' AS delivery, count(*) AS count
            FROM public.alert_registry
            WHERE alert_key LIKE %s AND status = 'reserved' AND details ? 'delivery'
            GROUP BY 1
            """, (PREFIX + "%",),
        ).fetchall()
    return {row["delivery"]: row["count"] for row in rows}


def record_confirmed_delivery(source):
    if source and (
        source.get("run_id"), source.get("run_attempt")
    ) == (os.getenv("GITHUB_RUN_ID"), os.getenv("GITHUB_RUN_ATTEMPT")):
        from scan_link_report import record_event

        record_event(source["bot"], source["index"], source["url"],
                     kind="telegram_sent", alert_kind=source["alert_kind"])


def update_delivery(key, delivery, **details):
    from postgres_storage import _connect

    shared_key = shared_alert_key(key)
    asin = shared_key.split("|", 1)[0] if shared_key and delivery == "sending" else None
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT details,
                EXISTS (SELECT 1 FROM public.product_blocks WHERE asin = %s) AS product_blocked
            FROM public.alert_registry
            WHERE alert_key = %s AND status = 'reserved'
            FOR UPDATE
            """,
            (asin, key),
        ).fetchone()
        if row is None:
            return False
        current = dict(row["details"])
        if current.get("delivery") != ("pending" if delivery == "sending" else "sending"):
            return False

        if delivery == "sending" and shared_key:
            if row.get("product_blocked"):
                write_delivery(connection, key, "suppressed", {"reason": "product_blocked"})
                return False
            token = str(uuid.uuid4())
            reserved = connection.execute(
                "SELECT public.reserve_alert(%s, %s, %s, now(), %s) AS reserved",
                (shared_key, TELEGRAM_SENDER_ID, token, SHARED_RESERVATION_SECONDS),
            ).fetchone()["reserved"]
            if not reserved:
                already_sent = connection.execute(
                    "SELECT 1 FROM public.alert_registry WHERE alert_key = %s AND status = 'sent'",
                    (shared_key,),
                ).fetchone()
                if already_sent:
                    write_delivery(connection, key, "suppressed", {"reason": "shared_alert_already_sent"})
                return False
            current["shared_reservation"] = token
        elif delivery != "sending" and shared_key and delivery != "uncertain":
            token = current.pop("shared_reservation")
            finished = connection.execute(
                "SELECT public.finish_alert(%s, %s, %s, %s, now()) AS finished",
                (shared_key, TELEGRAM_SENDER_ID, token, delivery == "sent"),
            ).fetchone()["finished"]
            if not finished:
                raise RuntimeError("Shared Telegram alert reservation changed before finalization.")

        payload = {**current, **details}
        if delivery == "sent":
            payload = details.copy()
            if current.get("source"):
                payload["source"] = current["source"]
        write_delivery(connection, key, delivery, payload)
        return True


def write_delivery(connection, key, delivery, details):
    sent = delivery == "sent"
    connection.execute(
        """
        UPDATE public.alert_registry
        SET status = CASE WHEN %s THEN 'sent' ELSE status END,
            sent_at = CASE WHEN %s THEN now() ELSE sent_at END,
            details = %s::jsonb,
            updated_at = now()
        WHERE alert_key = %s
        """,
        (sent, sent, json.dumps({**details, "delivery": delivery}), key),
    )


def telegram_payload(details, chat, thread, photo):
    payload = {"chat_id": chat, "parse_mode": "HTML"}
    if thread:
        payload["message_thread_id"] = int(thread)
    if details["keyboard"]:
        payload["reply_markup"] = details["keyboard"]
    # Pending entries created before the label was removed already contain it.
    text = details["text"].removeprefix("<b>بوت التجربة</b>\n\n").removeprefix("بوت التجربة\n\n")
    if photo:
        payload.update(photo=details["image_url"], caption=text)
    else:
        payload.update(text=text, link_preview_options={"is_disabled": True})
    return payload


def telegram_request(details, chat, thread, photo):
    payload = telegram_payload(details, chat, thread, photo)
    if photo and isinstance(payload["photo"], bytes):
        jpeg = payload.pop("photo")
        return {"data": payload, "files": {"photo": ("campaign.jpg", jpeg, "image/jpeg")}}
    return {"json": payload}


def utc_timestamp(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="seconds")


def waiting_for_promotions(details):
    source = details.get("source") or {}
    return (source.get("wait_for_promotions") and source.get("run_id")
            and source["run_id"] == os.getenv("GITHUB_RUN_ID")
            and source.get("run_attempt") == os.getenv("GITHUB_RUN_ATTEMPT"))


def deliver(read_pending, send, update, *, scan_done=None, seconds=DRAIN_SECONDS,
            now=time.time, sleep=time.sleep):
    """Recheck priorities before each send and follow new alerts until scanning ends."""
    deadline = None if scan_done else now() + seconds
    next_request = 0
    rate_limited_until = 0
    busy_until = {}
    attempts = Counter()
    sent = 0
    while True:
        current_time = now()
        if deadline is None and scan_done():
            deadline = current_time + seconds
            print("Scanners finished; draining remaining Telegram alerts.", flush=True)
        if deadline is not None and max(current_time, next_request) >= deadline:
            if rate_limited_until > current_time:
                print(f"Telegram queue deferred to the next run; cooldown ends {utc_timestamp(rate_limited_until)}.", flush=True)
            return sent
        if next_request > current_time:
            wait = next_request - current_time
            sleep(min(wait, POLL_INTERVAL) if deadline is None else wait)
            continue

        rows = read_pending()
        persisted_retry = max(
            (row["details"].get("retry_at", 0) for row in rows), default=0,
        )
        if persisted_retry > max(rate_limited_until, now()):
            rate_limited_until = persisted_retry
            remaining = math.ceil(persisted_retry - now())
            print(f"Telegram cooldown from an earlier run: {remaining}s remaining, ends {utc_timestamp(persisted_retry)}.", flush=True)
        next_request = max(next_request, persisted_retry)
        if next_request > now():
            continue

        busy_until = {key: until for key, until in busy_until.items() if until > current_time}
        ready = (row for row in rows if row["alert_key"] not in busy_until
                 and not (deadline is None and waiting_for_promotions(row["details"]))
                 and attempts[row["alert_key"]] < MAX_ATTEMPTS)
        row = max(ready, key=lambda candidate: candidate["details"]["priority"], default=None)
        if row is None:
            if deadline is not None:
                return sent
            sleep(POLL_INTERVAL)
            continue

        key, details = row["alert_key"], row["details"]
        if not update(key, "sending"):
            busy_until[key] = now() + CLAIM_RECHECK_SECONDS
            continue

        attempts[key] += 1
        if key.startswith(PREFIX + "digest|quantity|") and not details.get("text_only"):
            from promotion_digest import campaign_photo
            code = key.rsplit("|", 1)[-1]
            try:
                jpeg = campaign_photo(f"https://www.amazon.sa/promotion/psp/{code}")
            except Exception as error:
                print(f"Campaign screenshot {code} unavailable ({type(error).__name__}).")
                jpeg = None
            # Keep the screenshot local to this attempt. A pending notice from
            # an earlier scanner version uses the same campaign key.
            details = {**details, "image_url": jpeg}
        photo = bool(details["image_url"]) and not details.get("text_only")
        try:
            response = send(details, photo)
        except OSError as error:
            # A timeout can occur after Telegram accepted a message.
            update(key, "uncertain", reason="network_error")
            raise RuntimeError(f"Telegram delivery outcome is uncertain ({type(error).__name__}); queue paused.") from None
        next_request = now() + MIN_INTERVAL
        reply = {}
        with suppress(ValueError):
            decoded = response.json()
            if isinstance(decoded, dict):
                reply = decoded
        if response.ok and reply.get("ok"):
            if not update(key, "sent", message_id=reply.get("result", {}).get("message_id")):
                raise RuntimeError("Telegram accepted a message but its delivery could not be recorded.")
            record_confirmed_delivery(details.get("source"))
            sent += 1
            priority = details["priority"]
            label = f"{priority:.2f}% discount" if priority >= 0 else "promotion digest"
            if key.startswith(PREFIX + "digest|quantity|"):
                label = f"quantity campaign {key.rsplit('|', 1)[-1]} photo={photo}"
            print(f"Telegram sent: {label}.", flush=True)
            continue
        reply_code = reply.get("error_code")
        code = reply_code if isinstance(reply_code, int) else response.status_code
        if response.status_code == 429 or code == 429:
            parameters = reply.get("parameters")
            retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
            specified = isinstance(retry_after, int) and not isinstance(retry_after, bool) and retry_after > 0
            delay = RETRY_DELAYS_SECONDS[min(attempts[key], len(RETRY_DELAYS_SECONDS)) - 1]
            if specified:
                delay = max(delay, retry_after)
            received_at = now()
            next_request = rate_limited_until = received_at + delay
            method = "sendPhoto" if photo else "sendMessage"
            reported_wait = f"retry_after={retry_after}s" if specified else "retry_after missing or invalid"
            print(
                f"::warning title=Telegram HTTP 429::{method} limited at {utc_timestamp(received_at)}; "
                f"{reported_wait}; waiting {delay}s until {utc_timestamp(next_request)}.", flush=True,
            )
            update(key, "pending", retry_at=next_request)
            if attempts[key] == MAX_ATTEMPTS:
                print("Telegram retry limit reached for one alert; kept pending for the next run.", flush=True)
            continue
        if photo and code == 400:
            update(key, "pending", text_only=True)
            continue
        if code in {401, 403, 404}:
            update(key, "pending")
            raise RuntimeError(f"Telegram rejected the configured destination (HTTP {code}); queue preserved.")
        if code >= 500 or response.ok:
            update(key, "uncertain", reason=f"telegram_{code}")
            raise RuntimeError(f"Telegram delivery outcome is uncertain (HTTP {code}); queue paused.")
        update(key, "rejected", reason=f"telegram_{code}")
        print(f"Telegram rejected one message (HTTP {code}); preserved it for review.", flush=True)


def main():
    import requests

    parser = argparse.ArgumentParser()
    parser.add_argument("--scan-done", type=Path)
    args = parser.parse_args()
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    thread = os.getenv("TELEGRAM_MESSAGE_THREAD_ID")
    scan_done = args.scan_done.exists if args.scan_done else None
    if scan_done:
        print("Telegram sender is watching the queue while scanners run.", flush=True)
    recover_stale_deliveries()
    retired = suppress_legacy_quantity_notices()
    if retired:
        print(f"Retired {retired} pending per-product quantity notices.", flush=True)
    with requests.Session() as session:
        def send(details, photo):
            method = "sendPhoto" if photo else "sendMessage"
            return session.post(
                f"https://api.telegram.org/bot{token}/{method}",
                **telegram_request(details, chat, thread, photo),
                timeout=20,
            )

        sent = deliver(pending_messages, send, update_delivery, scan_done=scan_done)
    status = queue_status()
    print(f"Telegram queue: {sent} sent; {status.get('pending', 0)} pending; "
          f"{status.get('sending', 0)} interrupted or in flight; {status.get('uncertain', 0)} uncertain; "
          f"{status.get('rejected', 0)} rejected.", flush=True)


if __name__ == "__main__":
    main()
