"""Inline controls for temporary product blocks in Telegram alerts."""

from __future__ import annotations

import math
import time

import requests

_HTTP = requests.Session()


def _price_text(price: float | None) -> str | None:
    try:
        value = float(price)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return f"{value:.2f}".rstrip("0").rstrip(".")


def product_keyboard(asin: str, state: str = "open", price: float | None = None) -> dict:
    price_value = _price_text(price)
    suffix = f":{price_value}" if price_value is not None else ""
    if state == "edit":
        rows = [[
            {"text": "✅ فك الحجب", "callback_data": f"pb:unblock:{asin}{suffix}"},
            {"text": "↩️ رجوع", "callback_data": f"pb:back:{asin}{suffix}"},
        ]]
    elif state == "blocked":
        rows = [[
            {"text": "⏸ محجوب", "callback_data": f"pb:noop:{asin}{suffix}"},
            {"text": "⚙️ تعديل", "callback_data": f"pb:edit:{asin}{suffix}"},
        ]]
    else:
        rows = [[
            {"text": "⏳ حجب مؤقت", "style": "danger", "callback_data": f"pb:block:{asin}{suffix}"},
        ]]
    return {"inline_keyboard": rows}


def edit_product_keyboard(
    token: str, chat_id: str, message_id: int, asin: str,
    state: str, price: float | None = None,
) -> bool:
    payload = {
        "chat_id": chat_id,
        "message_id": int(message_id),
        "reply_markup": product_keyboard(asin, state, price),
    }
    for attempt in range(3):
        delay = 1
        try:
            response = _HTTP.post(
                f"https://api.telegram.org/bot{token}/editMessageReplyMarkup",
                json=payload,
                timeout=8,
            )
        except (requests.Timeout, requests.ConnectionError) as error:
            reason = type(error).__name__
        except requests.RequestException as error:
            print(f"Telegram keyboard edit failed: {type(error).__name__}.")
            return False
        else:
            try:
                result = response.json()
            except ValueError:
                result = {}
            if not isinstance(result, dict):
                result = {}
            description = str(result.get("description") or "")
            if response.ok and result.get("ok"):
                return True
            if response.status_code == 400 and "message is not modified" in description.lower():
                return True

            reason = f"HTTP {response.status_code}"
            if description:
                reason += f": {description[:160]}"
            if response.status_code == 429:
                parameters = result.get("parameters") or {}
                retry_after = parameters.get("retry_after", delay) if isinstance(parameters, dict) else delay
                if not isinstance(retry_after, (int, float)) or not 0 <= retry_after <= 10:
                    print(f"Telegram keyboard edit deferred: {reason}.")
                    return False
                delay = retry_after
            elif response.status_code < 500:
                print(f"Telegram keyboard edit failed: {reason}.")
                return False

        if attempt < 2:
            time.sleep(delay)

    print(f"Telegram keyboard edit failed after 3 attempts: {reason}.")
    return False
