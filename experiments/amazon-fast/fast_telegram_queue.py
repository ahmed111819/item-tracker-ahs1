"""Persistent, priority-ordered Telegram delivery for the experimental scanners."""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from contextlib import suppress

PREFIX = "fast-test|"
TELEGRAM_SENDER_ID = "fast-test-telegram"
SHARED_RESERVATION_SECONDS = 1800
MIN_INTERVAL = 5
DRAIN_SECONDS = 600


def shared_alert_key(queue_key):
    """Return the key used by the original scanners for this product alert."""
    if not queue_key.startswith(PREFIX):
        raise ValueError("Experimental queue key is missing its prefix.")
    key = queue_key.removeprefix(PREFIX)
    return None if key.startswith("digest|") else key


def enqueue(key, *, priority, text, image_url=None, keyboard=None):
    from postgres_storage import _connect

    if not math.isfinite(priority) or not -1 <= priority <= 100:
        raise ValueError("Telegram priority must be a finite percentage or -1 for a digest.")
    payload = json.dumps({
        "delivery": "pending",
        "priority": priority,
        "text": text,
        "image_url": image_url,
        "keyboard": keyboard,
    }, ensure_ascii=False, allow_nan=False)
    queue_key = PREFIX + key
    with _connect() as connection:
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


def enqueue_digest(messages):
    for index, message in enumerate(messages, start=1):
        key = f"digest|{os.environ['GITHUB_RUN_ID']}|{index}"
        enqueue(key, priority=-1, text=message)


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


def update_delivery(key, delivery, **details):
    from postgres_storage import _connect

    shared_key = shared_alert_key(key)
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT details FROM public.alert_registry
            WHERE alert_key = %s AND status = 'reserved'
            FOR UPDATE
            """,
            (key,),
        ).fetchone()
        if row is None:
            return False
        current = dict(row["details"])
        if current.get("delivery") != ("pending" if delivery == "sending" else "sending"):
            return False

        if delivery == "sending" and shared_key:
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

        payload = details if delivery == "sent" else {**current, **details}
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
    if photo:
        payload.update(photo=details["image_url"], caption=details["text"])
    else:
        payload.update(text=details["text"], link_preview_options={"is_disabled": True})
    return payload


def deliver(rows, send, update, *, seconds=DRAIN_SECONDS, now=time.time, sleep=time.sleep):
    """Send the highest discounts first and preserve arrival order on ties."""
    deadline = now() + seconds
    next_request = max((row["details"].get("retry_at", 0) for row in rows), default=0)
    sent = 0
    for row in sorted(rows, key=lambda row: -row["details"]["priority"]):
        key, details = row["alert_key"], row["details"]
        photo = bool(details["image_url"])
        while True:
            ready = max(now(), next_request)
            if ready >= deadline:
                return sent
            sleep(max(0, ready - now()))
            if not update(key, "sending"):
                break
            try:
                response = send(details, photo)
            except OSError:
                # A timeout can occur after Telegram accepted a message.
                update(key, "uncertain", reason="network_error")
                print("Telegram delivery outcome is uncertain; paused the queue.", flush=True)
                return sent
            next_request = now() + MIN_INTERVAL
            reply = {}
            with suppress(ValueError):
                decoded = response.json()
                if isinstance(decoded, dict):
                    reply = decoded
            if response.ok and reply.get("ok"):
                update(key, "sent", message_id=reply.get("result", {}).get("message_id"))
                sent += 1
                break
            code = reply.get("error_code") or response.status_code
            if code == 429:
                with suppress(TypeError, ValueError):
                    delay = max(MIN_INTERVAL, int(reply.get("parameters", {}).get("retry_after", MIN_INTERVAL)))
                    next_request = now() + delay
                update(key, "pending", retry_at=next_request)
                print(f"Telegram asked to wait {max(0, round(next_request - now()))}s.", flush=True)
                continue
            if photo and code == 400:
                update(key, "pending")
                photo = False
                continue
            if code in {401, 403, 404}:
                update(key, "pending")
                raise RuntimeError(f"Telegram rejected the configured destination (HTTP {code}); queue preserved.")
            if code >= 500 or response.ok:
                update(key, "uncertain", reason=f"telegram_{code}")
                print(f"Telegram outcome is uncertain (HTTP {code}); paused the queue.", flush=True)
                return sent
            update(key, "rejected", reason=f"telegram_{code}")
            print(f"Telegram rejected one message (HTTP {code}); preserved it for review.", flush=True)
            break
    return sent


def main():
    import requests

    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    thread = os.getenv("TELEGRAM_MESSAGE_THREAD_ID")
    rows = pending_messages()
    with requests.Session() as session:
        def send(details, photo):
            method = "sendPhoto" if photo else "sendMessage"
            return session.post(
                f"https://api.telegram.org/bot{token}/{method}",
                json=telegram_payload(details, chat, thread, photo),
                timeout=20,
            )

        sent = deliver(rows, send, update_delivery)
    print(f"Telegram queue: {sent} sent; {len(pending_messages())} pending.", flush=True)


if __name__ == "__main__":
    main()
