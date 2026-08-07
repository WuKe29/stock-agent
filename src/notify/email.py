"""SMTP email sender (blocking; call via asyncio.to_thread).

Retries are deliberately split around one moment: whether the message body has
already been handed to the server.

Over a proxied or VPN'd route to the SMTP host, the observed failure is that
the server accepts AUTH, MAIL FROM, RCPT TO and the body, then the 250
acknowledgement never makes it back. The client raises
`SMTPServerDisconnected` for a message that was in fact delivered. Retrying
that produces duplicates — confirmed in testing, where four "failed" sends all
arrived.

So a failure *before* the handoff is retried (nothing was transmitted, another
attempt is free), and a failure *after* it is not (delivery is unknowable from
here, and a duplicate report is worse than a logged warning).
"""

import logging
import smtplib
import time
from email.message import EmailMessage

from src.config import (
    SMTP_FROM, SMTP_HOST, SMTP_PASSWORD, SMTP_PORT, SMTP_TO, SMTP_USER,
)

logger = logging.getLogger(__name__)

SEND_ATTEMPTS = 3
RETRY_BACKOFF = 2.0          # seconds, multiplied by the attempt number

# Failures worth another try: the connection died, not the request.
TRANSIENT = (
    smtplib.SMTPServerDisconnected,
    smtplib.SMTPConnectError,
    smtplib.SMTPHeloError,
    TimeoutError,
    ConnectionError,
    OSError,
)
# Failures that will repeat identically no matter how often we ask.
PERMANENT = (
    smtplib.SMTPAuthenticationError,
    smtplib.SMTPRecipientsRefused,
    smtplib.SMTPSenderRefused,
    smtplib.SMTPDataError,
)


def _build(subject: str, text: str, html: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SMTP_FROM
    msg["To"] = SMTP_TO
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


class AmbiguousDelivery(Exception):
    """The connection dropped after the body was handed over.

    The server may well have queued the message; we simply never heard the
    acknowledgement. Never retried — that is how you send the same report twice.
    """


def _deliver(msg: EmailMessage) -> None:
    # 465 = implicit TLS, anything else = STARTTLS (587 and friends)
    conn = (smtplib.SMTP_SSL if SMTP_PORT == 465 else smtplib.SMTP)(
        SMTP_HOST, SMTP_PORT, timeout=30
    )
    with conn as s:
        if SMTP_PORT != 465:
            s.starttls()
        s.login(SMTP_USER, SMTP_PASSWORD)
        # Everything above is safely repeatable; nothing has been sent yet.
        try:
            s.send_message(msg)
        except (smtplib.SMTPServerDisconnected, TimeoutError, ConnectionError) as e:
            raise AmbiguousDelivery(str(e) or type(e).__name__) from e


def _retryable(exc: BaseException) -> bool:
    """Whether trying again could plausibly succeed without duplicating.

    `smtplib.SMTPException` subclasses `OSError`, so a broad OSError check
    would sweep in permanent refusals too; the explicit guards come first.
    """
    if isinstance(exc, (AmbiguousDelivery, PERMANENT)):
        return False
    if isinstance(exc, smtplib.SMTPResponseException):
        return not 500 <= exc.smtp_code < 600   # 5xx is a refusal, 4xx means later
    return isinstance(exc, TRANSIENT)


def send_email(subject: str, text: str, html: str = "") -> None:
    if not (SMTP_HOST and SMTP_USER and SMTP_PASSWORD and SMTP_TO):
        raise RuntimeError("SMTP not configured (SMTP_HOST/USER/PASSWORD/TO)")

    msg = _build(subject, text, html)
    for attempt in range(1, SEND_ATTEMPTS + 1):
        try:
            _deliver(msg)
            logger.info(
                "email sent%s: %s",
                f" on attempt {attempt}" if attempt > 1 else "", subject,
            )
            return
        except AmbiguousDelivery as e:
            # Treated as sent: the server took the body, only the ack was lost.
            logger.warning(
                "email handed off but not acknowledged (%s) — assuming delivered, "
                "not retrying to avoid a duplicate: %s", e, subject,
            )
            return
        except Exception as e:
            if not _retryable(e) or attempt == SEND_ATTEMPTS:
                logger.error(
                    "email failed (%s) after %d attempt(s): %s",
                    type(e).__name__, attempt, subject,
                )
                raise
            wait = RETRY_BACKOFF * attempt
            logger.warning(
                "email attempt %d/%d failed (%s), retrying in %.0fs",
                attempt, SEND_ATTEMPTS, type(e).__name__, wait,
            )
            time.sleep(wait)
