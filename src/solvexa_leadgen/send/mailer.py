"""Plain-text email construction and Gmail API delivery."""

import base64
import logging
import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Any

from googleapiclient.errors import HttpError

from solvexa_leadgen.config import Settings

logger = logging.getLogger(__name__)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_LINK_RE = re.compile(r"(?:https?://|www\.)[^\s<>]+", re.IGNORECASE)


@dataclass(frozen=True)
class SendReceipt:
    """Identifiers Gmail returns for a sent message."""

    gmail_message_id: str
    thread_id: str
    message_id: str | None


def _footer(settings: Settings) -> str:
    address = settings.business_address.strip()
    normalized_address = address.casefold()
    if (
        not address
        or "example street" in normalized_address
        or normalized_address.startswith("your ")
    ):
        raise ValueError("A real BUSINESS_ADDRESS is required to send email")
    return (
        f"--\n{settings.sender_name}\nSolvexa\n{address}\n\n"
        'Not interested? Reply "no thanks" and I won\'t email you again.'
    )


def build_message(
    to: str,
    subject: str,
    body: str,
    settings: Settings,
    in_reply_to: str | None = None,
) -> EmailMessage:
    """Build a plain-text message with compliance footer and unsubscribe header."""
    recipient = to.strip()
    if not _EMAIL_RE.fullmatch(recipient):
        raise ValueError("Recipient must be a valid email address")
    if not subject.strip() or "\r" in subject or "\n" in subject:
        raise ValueError("Subject must be non-empty and contain no line breaks")
    content = f"{body.strip()}\n\n{_footer(settings)}"
    if len(_LINK_RE.findall(content)) > 1:
        raise ValueError("Email body and footer may contain at most one link")

    message = EmailMessage()
    message["To"] = recipient
    message["From"] = formataddr((settings.sender_name, settings.sender_email))
    message["Subject"] = subject.strip()
    message["Message-ID"] = make_msgid(
        domain=settings.sender_email.partition("@")[2] or "localhost"
    )
    message["List-Unsubscribe"] = (
        f"<mailto:{settings.sender_email}?subject=unsubscribe>"
    )
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to
    message.set_content(content)
    return message


def _header(headers: list[dict[str, str]], name: str) -> str | None:
    for header in headers:
        if header.get("name", "").casefold() == name.casefold():
            return header.get("value")
    return None


def send_message(
    service: Any,
    message: EmailMessage,
    thread_id: str | None = None,
) -> SendReceipt:
    """Send a MIME message and retrieve its threading metadata."""
    raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    payload: dict[str, str] = {"raw": raw_message}
    if thread_id:
        payload["threadId"] = thread_id
    sent = service.users().messages().send(userId="me", body=payload).execute()
    gmail_message_id = sent.get("id")
    resolved_thread_id = sent.get("threadId")
    if not gmail_message_id or not resolved_thread_id:
        raise ValueError("Gmail send response did not include message and thread IDs")

    try:
        metadata = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=gmail_message_id,
                format="metadata",
                metadataHeaders=["Message-ID"],
            )
            .execute()
        )
        headers = metadata.get("payload", {}).get("headers", [])
    except HttpError as error:
        logger.warning(
            "Message %s sent, but Gmail metadata lookup failed (%s); "
            "using its submitted Message-ID",
            gmail_message_id,
            error.resp.status,
        )
        headers = []
    return SendReceipt(
        gmail_message_id=gmail_message_id,
        thread_id=resolved_thread_id,
        message_id=_header(headers, "Message-ID") or message.get("Message-ID"),
    )
