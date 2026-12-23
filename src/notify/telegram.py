"""Telegram bot: sends proposals with confirm buttons, polls for the answer.

Long polling is deliberate — the bot dials out to Telegram, so this works from
a NAS behind NAT with no public IP, port forwarding, or inbound firewall rule.

Every callback is checked against TELEGRAM_CHAT_ID before it is acted on: the
buttons place real orders, so a message from any other chat is discarded.
"""

import asyncio
import logging
import os
from typing import Awaitable, Callable, Optional

import httpx

from src.config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_PROXY

logger = logging.getLogger(__name__)

_API = "https://api.telegram.org/bot{token}/{method}"

# Seconds to hold each getUpdates call. Lower it if a proxy cuts long connections.
POLL_TIMEOUT = int(os.getenv("TELEGRAM_POLL_TIMEOUT", "25"))


def configured() -> bool:
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)


async def _call(method: str, payload: dict, timeout: float = 30) -> dict:
    """POST to the Bot API.

    api.telegram.org is unreachable from some networks (mainland China among
    them), so TELEGRAM_PROXY routes just these calls through a local proxy —
    scoped deliberately, so broker and model traffic keep going direct.
    """
    url = _API.format(token=TELEGRAM_BOT_TOKEN, method=method)
    kwargs = {"timeout": timeout}
    if TELEGRAM_PROXY:
        kwargs["proxy"] = TELEGRAM_PROXY
    async with httpx.AsyncClient(**kwargs) as client:
        r = await client.post(url, json=payload)
        r.raise_for_status()
        data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram {method} failed: {data}")
    return data.get("result")


async def send_message(text: str, buttons: Optional[list[list[tuple]]] = None) -> dict:
    """Send plain text. `buttons` = rows of (label, callback_data).

    Plain text on purpose: the body often contains model-written prose, and
    Telegram's Markdown parser rejects the whole message on an unmatched `*`
    or `_`. A dropped trade alert is worse than unstyled text.
    """
    if not configured():
        raise RuntimeError("Telegram not configured (TELEGRAM_BOT_TOKEN/CHAT_ID)")
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text[:4000],
        "disable_web_page_preview": True,
    }
    if buttons:
        payload["reply_markup"] = {
            "inline_keyboard": [
                [{"text": label, "callback_data": data} for label, data in row]
                for row in buttons
            ]
        }
    return await _call("sendMessage", payload)


async def edit_message(chat_id, message_id: int, text: str) -> None:
    """Rewrite a sent message and drop its buttons (used after a decision)."""
    try:
        await _call("editMessageText", {
            "chat_id": chat_id, "message_id": message_id, "text": text[:4000],
        })
    except Exception as e:
        logger.warning("editMessageText failed: %s", e)


async def _answer(callback_id: str, text: str = "") -> None:
    try:
        await _call("answerCallbackQuery", {
            "callback_query_id": callback_id, "text": text[:200],
        })
    except Exception as e:
        logger.warning("answerCallbackQuery failed: %s", e)


async def poll_loop(handler: Callable[[str, dict], Awaitable[str]]) -> None:
    """Long-poll getUpdates forever, dispatching button presses to `handler`.

    handler(callback_data, callback_query) -> short text to show the user.
    """
    if not configured():
        logger.info("Telegram polling disabled (not configured)")
        return

    offset: Optional[int] = None
    logger.info("Telegram polling started (long-poll %ss)", POLL_TIMEOUT)
    while True:
        try:
            updates = await _call(
                "getUpdates",
                {"offset": offset, "timeout": POLL_TIMEOUT,
                 "allowed_updates": ["callback_query"]},
                timeout=POLL_TIMEOUT + 15,
            ) or []
            for u in updates:
                offset = u["update_id"] + 1
                cq = u.get("callback_query")
                if not cq:
                    continue
                chat_id = str(cq.get("message", {}).get("chat", {}).get("id", ""))
                if chat_id != str(TELEGRAM_CHAT_ID):
                    logger.warning("ignoring callback from unauthorized chat %s", chat_id)
                    await _answer(cq["id"], "unauthorized")
                    continue
                try:
                    reply = await handler(cq.get("data", ""), cq)
                except Exception as e:
                    logger.exception("callback handler failed")
                    reply = f"处理失败：{e}"
                await _answer(cq["id"], reply)
        except asyncio.CancelledError:
            logger.info("Telegram polling stopped")
            raise
        except (httpx.RemoteProtocolError, httpx.ReadTimeout, httpx.ConnectTimeout) as e:
            # Proxies routinely drop a long-poll that is holding with no data.
            # Expected noise, not a fault: reconnect promptly and stay quiet.
            logger.debug("telegram long-poll dropped (%s), reconnecting", type(e).__name__)
            await asyncio.sleep(1)
        except Exception as e:
            logger.error("telegram poll error: %s", type(e).__name__)
            await asyncio.sleep(5)   # back off, then keep going
