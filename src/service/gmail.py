"""Send UTF-8 MIME messages using the authenticated Gmail account."""

import base64
import logging
from email.headerregistry import Address
from email.message import EmailMessage

from googleapiclient.errors import HttpError
from markdown_it import MarkdownIt

logger = logging.getLogger(__name__)
MARKDOWN = MarkdownIt("js-default", {"html": False, "linkify": False}).disable("image")


class EmailSendError(ValueError):
    """Gmail rejected a send or its outcome could not be confirmed."""


MAX_ADDRESSES = 10


def split_addresses(value: str) -> list[str]:
    """Comma- or semicolon-separated addresses, trimmed, in order."""
    return [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]


def normalize_addresses(value: str) -> str:
    """The canonical "a@x.com, b@y.com" form stored in drafts and sent in headers."""
    return ", ".join(split_addresses(value))


def _create_client():
    from googleapiclient.discovery import build

    from auth import get_credentials
    from scopes import SCOPES

    return build("gmail", "v1", credentials=get_credentials(SCOPES), cache_discovery=False)


def validate_email(recipient_email: str, subject: str, content: str, cc_email: str = "") -> None:
    """Validate an editable draft without contacting Gmail.

    recipient_email holds one or more comma-separated addresses; cc_email zero or more.
    """
    if any(character in recipient_email + cc_email + subject for character in "\r\n"):
        raise EmailSendError("Recipients and subject must not contain line breaks.")
    to, cc = split_addresses(recipient_email), split_addresses(cc_email)
    if not to:
        raise EmailSendError("Provide at least one valid email address, such as user@example.com.")
    if len(to) + len(cc) > MAX_ADDRESSES:
        raise EmailSendError(f"Use at most {MAX_ADDRESSES} addresses in To and Cc together.")
    for value in to + cc:
        try:
            address = Address(addr_spec=value)
            if not address.username or not address.domain:
                raise ValueError
            address.addr_spec.encode("ascii")
        except (ValueError, IndexError) as exc:
            raise EmailSendError(
                f"{value!r} is not a valid email address, such as user@example.com."
            ) from exc
    if not subject.strip() or not content.strip():
        raise EmailSendError("Email subject and content must not be empty.")


def send_email(
    recipient_email: str, subject: str, content: str, cc_email: str = ""
) -> dict[str, str]:
    """Send once to every To and Cc address; a transport failure must not trigger a blind resend."""
    validate_email(recipient_email, subject, content, cc_email)
    recipient_email, cc_email = normalize_addresses(recipient_email), normalize_addresses(cc_email)
    message = EmailMessage()
    message["To"] = recipient_email
    if cc_email:
        message["Cc"] = cc_email
    message["Subject"] = subject.strip()
    message.set_content(content, charset="utf-8")
    message.add_alternative(
        '<div dir="auto" style="font-family:Arial,sans-serif;line-height:1.6">'
        + MARKDOWN.render(content)
        + "</div>",
        subtype="html",
        charset="utf-8",
    )
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    try:
        client = _create_client()
    except Exception as exc:
        logger.error("Gmail client initialization failed (%s)", type(exc).__name__)
        raise EmailSendError(
            "Could not initialize Gmail; check OAuth credentials and access."
        ) from exc
    try:
        logger.info("Sending Gmail message")
        result = (
            # `userId="me"` tells Gmail to use the account authenticated by OAuth credentials**.
            client.users().messages().send(userId="me", body={"raw": raw}).execute(num_retries=0)
        )
    except HttpError as exc:
        logger.error("Gmail send HTTP %s: %s", exc.resp.status, exc.reason)
        if exc.resp.status >= 500:
            raise EmailSendError(
                "Gmail send outcome is uncertain. Check Sent mail before retrying."
            ) from exc
        raise EmailSendError(
            f"Gmail rejected the email (HTTP {exc.resp.status}): {exc.reason}"
        ) from exc
    except Exception as exc:
        logger.error("Gmail send outcome uncertain (%s)", type(exc).__name__)
        raise EmailSendError(
            "Gmail send outcome is uncertain. Check Sent mail before retrying."
        ) from exc
    finally:
        try:
            client.close()
        except Exception:
            logger.warning("Could not close Gmail client")
    if not result.get("id"):
        raise EmailSendError("Gmail returned no message ID. Check Sent mail before retrying.")
    logger.info("Gmail accepted message id=%s", result["id"])
    sent = {"status": "sent", "recipient_email": recipient_email, "message_id": result["id"]}
    if cc_email:
        sent["cc_email"] = cc_email
    return sent
