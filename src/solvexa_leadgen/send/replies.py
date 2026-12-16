"""Reply, bounce, and opt-out processing for Gmail threads and inbox mail."""

import argparse
import base64
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from pathlib import Path
from typing import Any

from googleapiclient.errors import HttpError

from solvexa_leadgen.config import Settings, get_settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.send.auth import get_gmail_service

logger = logging.getLogger(__name__)
_OPT_OUT_RE = re.compile(
    r"\b(?:unsubscribe|opt[ -]?out|remove me|take me off|no thanks|"
    r"not interested|stop (?:emailing|sending|contacting)|"
    r"do not (?:contact|email)|don't (?:contact|email))\b",
    re.IGNORECASE,
)
_QUOTED_REPLY_RE = re.compile(
    r"^\s*(?:>|On .{1,200}wrote:|-{2,}\s*Original Message\s*-{2,}|From:\s)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ReplyCheck:
    """Counts of thread replies, bounces, and opt-outs processed."""

    replies: int = 0
    bounces: int = 0
    opt_outs: int = 0
    alerts_sent: int = 0
    alert_failures: int = 0


def _header(message: dict[str, Any], name: str) -> str:
    payload = message.get("payload") or {}
    for header in payload.get("headers", []):
        if header.get("name", "").casefold() == name.casefold():
            return str(header.get("value", ""))
    return ""


def _decode_part(part: dict[str, Any]) -> str:
    data = (part.get("body") or {}).get("data")
    if not data:
        return ""
    padding = "=" * (-len(data) % 4)
    decoded = base64.urlsafe_b64decode(data + padding)
    return decoded.decode("utf-8", errors="replace")


def _plain_text(payload: dict[str, Any]) -> str:
    """Extract plain-text MIME parts without interpreting HTML markup."""
    parts = payload.get("parts") or []
    if parts:
        return "\n".join(
            text for part in parts for text in [_plain_text(part)] if text.strip()
        )
    if payload.get("mimeType") == "text/plain":
        return _decode_part(payload)
    return ""


def _unquoted_text(value: str) -> str:
    kept_lines: list[str] = []
    for line in value.splitlines():
        if _QUOTED_REPLY_RE.match(line):
            break
        kept_lines.append(line)
    return "\n".join(kept_lines)


def _sender_address(message: dict[str, Any]) -> str:
    return parseaddr(_header(message, "From"))[1].strip().casefold()


def _is_bounce(address: str) -> bool:
    local_part = address.partition("@")[0]
    return local_part.startswith(("mailer-daemon", "postmaster"))


def _message_text(message: dict[str, Any]) -> str:
    payload = message.get("payload") or {}
    content = _plain_text(payload)
    if not content:
        content = str(message.get("snippet", ""))
    subject = _header(message, "Subject")
    return _unquoted_text(f"{subject}\n{content}")


def _suppress(
    connection: Any,
    email: str,
    reason: str,
    timestamp: str,
) -> None:
    normalized_email = email.strip().casefold()
    if not normalized_email:
        return
    connection.execute(
        "INSERT OR IGNORE INTO suppression (email, reason) VALUES (?, ?)",
        (normalized_email, reason),
    )
    connection.execute(
        """
        UPDATE leads SET send_status = 'unsubscribed', updated_at = ?
        WHERE lower(email) = ? AND send_status NOT IN ('bounced', 'unsubscribed')
        """,
        (timestamp, normalized_email),
    )


def _record_thread_result(
    connection: Any,
    lead: Any,
    result: str,
    message_text: str,
    timestamp: str,
) -> None:
    if result in {"bounced", "unsubscribed"}:
        reason = "bounce" if result == "bounced" else "opt-out reply"
        _suppress(connection, lead["email"], reason, timestamp)
        if result == "bounced":
            connection.execute(
                """
                UPDATE leads SET send_status = 'bounced', updated_at = ?
                WHERE id = ?
                """,
                (timestamp, lead["id"]),
            )
    else:
        connection.execute(
            """
            UPDATE leads SET send_status = 'replied', updated_at = ?
            WHERE id = ? AND send_status IN ('active', 'finished')
            """,
            (timestamp, lead["id"]),
        )
    connection.execute(
        """
        INSERT INTO pipeline_events (lead_id, stage, outcome, details, occurred_at)
        VALUES (?, 'sender', ?, ?, ?)
        """,
        (lead["id"], result, message_text[:500], timestamp),
    )


def _send_reply_alert(
    service: Any,
    alert_email: str,
    sender_email: str,
    sender_name: str,
    contact_email: str,
    company: str,
    reply_text: str,
) -> None:
    """Send an optional internal notification for a real prospect reply."""
    message = EmailMessage()
    message["To"] = alert_email
    message["From"] = formataddr((sender_name, sender_email))
    message["Subject"] = "New lead reply received"
    message.set_content(
        f"A lead replied and needs a response.\n\n"
        f"Contact: {contact_email}\n"
        f"Company: {company}\n\n"
        f"Reply excerpt:\n{reply_text[:1000]}"
    )
    raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    response = (
        service.users()
        .messages()
        .send(userId="me", body={"raw": raw_message})
        .execute()
    )
    if not response.get("id"):
        raise ValueError("Gmail alert response did not include a message ID")


def check_threads(
    service: Any,
    database_path: Path | str | None = None,
    sender_email: str | None = None,
    settings: Settings | None = None,
) -> ReplyCheck:
    """Stop sequences on any reply and suppress bounces or explicit opt-outs."""
    app_settings = settings or get_settings()
    own_address = (sender_email or app_settings.sender_email).casefold()
    initialize_database(database_path)
    connection = get_connection(database_path)
    counters = {
        "replied": 0,
        "bounced": 0,
        "unsubscribed": 0,
        "alerts_sent": 0,
        "alert_failures": 0,
    }
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    try:
        leads = connection.execute(
            """
            SELECT id, email, company, thread_id, send_status FROM leads
            WHERE send_status IN ('active', 'finished') AND thread_id IS NOT NULL
            ORDER BY id
            """
        ).fetchall()
        for lead in leads:
            thread = (
                service.users()
                .threads()
                .get(userId="me", id=lead["thread_id"], format="full")
                .execute()
            )
            external_messages = [
                message
                for message in thread.get("messages", [])
                if _sender_address(message) != own_address
            ]
            bounce = next(
                (
                    message
                    for message in external_messages
                    if _is_bounce(_sender_address(message))
                ),
                None,
            )
            if bounce is not None:
                result = "bounced"
                text = _message_text(bounce)
            elif external_messages:
                latest = max(
                    external_messages,
                    key=lambda item: int(item.get("internalDate", 0)),
                )
                opt_out = next(
                    (
                        message
                        for message in external_messages
                        if _OPT_OUT_RE.search(_message_text(message))
                    ),
                    None,
                )
                selected = opt_out or latest
                text = _message_text(selected)
                result = "unsubscribed" if opt_out is not None else "replied"
            else:
                continue

            with connection:
                _record_thread_result(connection, lead, result, text, timestamp)
            counters[result] += 1
            if result == "replied":
                logger.warning("REPLY: %s | %s", lead["email"], text[:100].strip())
                if app_settings.alert_email:
                    try:
                        _send_reply_alert(
                            service,
                            app_settings.alert_email,
                            app_settings.sender_email,
                            app_settings.sender_name,
                            lead["email"],
                            lead["company"],
                            text,
                        )
                    except HttpError as error:
                        counters["alert_failures"] += 1
                        logger.error(
                            "ALERT FAILED for reply from %s (Gmail status %s)",
                            lead["email"],
                            error.resp.status,
                        )
                    else:
                        counters["alerts_sent"] += 1
            else:
                logger.warning("%s: %s", result.upper(), lead["email"])
    finally:
        connection.close()

    return ReplyCheck(
        replies=counters["replied"],
        bounces=counters["bounced"],
        opt_outs=counters["unsubscribed"],
        alerts_sent=counters["alerts_sent"],
        alert_failures=counters["alert_failures"],
    )


def inbox_optouts(
    service: Any,
    database_path: Path | str | None = None,
    sender_email: str | None = None,
) -> int:
    """Process opt-out messages outside known lead threads."""
    app_settings = get_settings()
    own_address = (sender_email or app_settings.sender_email).casefold()
    query = (
        'in:inbox (unsubscribe OR "remove me" OR "take me off" '
        'OR "stop emailing" OR "stop sending" OR "stop contacting" '
        'OR "do not contact" OR "do not email" OR "don\'t email" '
        'OR "not interested" OR "no thanks" OR "opt out")'
    )
    initialize_database(database_path)
    connection = get_connection(database_path)
    processed: set[str] = set()
    page_token: str | None = None
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    try:
        while True:
            arguments: dict[str, str] = {"userId": "me", "q": query}
            if page_token:
                arguments["pageToken"] = page_token
            result = service.users().messages().list(**arguments).execute()
            for entry in result.get("messages", []):
                message = (
                    service.users()
                    .messages()
                    .get(userId="me", id=entry["id"], format="full")
                    .execute()
                )
                address = _sender_address(message)
                if (
                    not address
                    or address == own_address
                    or address in processed
                    or not _OPT_OUT_RE.search(_message_text(message))
                ):
                    continue
                with connection:
                    _suppress(connection, address, "inbox opt-out", timestamp)
                processed.add(address)
                logger.warning("OPT-OUT: %s", address)
            page_token = result.get("nextPageToken")
            if not page_token:
                break
    finally:
        connection.close()
    return len(processed)


def main() -> None:
    """Run Gmail reply and suppression processing."""
    parser = argparse.ArgumentParser(description="Check Gmail replies and opt-outs")
    parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = get_settings()
    service = get_gmail_service(settings)
    result = check_threads(service, settings=settings)
    inbox_count = inbox_optouts(service)
    print(
        f"Replies {result.replies}, bounces {result.bounces}, "
        f"thread opt-outs {result.opt_outs}, inbox opt-outs {inbox_count}"
        f", alerts sent {result.alerts_sent}, alert failures {result.alert_failures}"
    )


if __name__ == "__main__":
    main()
