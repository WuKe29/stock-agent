"""Outbound notification channels (Telegram / email).

`notify()` routes a message by *kind* and never raises — a broken mail server
must not take down a scheduled run.

Routing exists because the channels are good at different things: a trade
proposal wants Telegram's instant push and tap-to-confirm button (and needs no
inbound network path), while a daily report wants an HTML table that stays
searchable in a mailbox for months.

Routing never drops a message. If the channel a kind asks for isn't configured,
delivery falls back to whatever *is* — a trade proposal vanishing because of a
typo in an env var is a far worse failure than one arriving on the wrong
channel.
"""

import asyncio
import logging

from src.config import NOTIFY_CHANNELS, NOTIFY_ROUTES

logger = logging.getLogger(__name__)

DEFAULT_ROUTES = {
    "proposal": ["telegram"],
    "report": ["email"],
    "alert": ["telegram", "email"],
}


def _configured(channel: str) -> bool:
    """Whether a channel has enough config to actually deliver."""
    from src import config
    if channel == "telegram":
        return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)
    if channel == "email":
        return bool(config.SMTP_HOST and config.SMTP_USER and config.SMTP_TO)
    return False


def resolve(kind: str) -> list[str]:
    """Channels to use for `kind`, restricted to ones that can deliver."""
    enabled = [c for c in NOTIFY_CHANNELS if _configured(c)]
    if not enabled:
        return []

    wanted = NOTIFY_ROUTES.get(kind)
    if wanted is None:
        wanted = DEFAULT_ROUTES.get(kind, NOTIFY_CHANNELS)

    picked = [c for c in wanted if c in enabled]
    if picked:
        return picked

    # Routed channel unusable — deliver anyway rather than lose the message.
    logger.warning(
        "notify kind=%r routed to %s, none usable; falling back to %s",
        kind, wanted, enabled,
    )
    return enabled


async def notify(
    subject: str,
    text: str,
    *,
    kind: str = "alert",
    html: str = "",
    buttons=None,
) -> None:
    """Send to the channels configured for `kind`.

    `buttons` is Telegram-only. `html` is email-only; when a caller doesn't
    supply one the plain text is wrapped in the standard frame, so no email
    ever goes out as bare unstyled text.
    """
    channels = resolve(kind)
    if not channels:
        logger.warning(
            "notify(%r) dropped: no usable channel (NOTIFY_CHANNELS=%s)",
            subject, NOTIFY_CHANNELS,
        )
        return

    tasks = []
    if "telegram" in channels:
        from src.notify.telegram import send_message
        tasks.append(send_message(f"{subject}\n\n{text}", buttons=buttons))
    if "email" in channels:
        from src.notify.email import send_email
        from src.notify.render import simple_html
        tasks.append(asyncio.to_thread(
            send_email, subject, text, html or simple_html(subject, text)))

    for result in await asyncio.gather(*tasks, return_exceptions=True):
        if isinstance(result, Exception):
            logger.error("notification channel failed: %s", result)
