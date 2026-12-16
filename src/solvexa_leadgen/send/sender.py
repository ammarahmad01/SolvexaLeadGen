"""Safe, rate-limited Gmail sending for approved leads."""

import argparse
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from googleapiclient.errors import HttpError

from solvexa_leadgen.config import Settings, get_settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.send.auth import get_gmail_service
from solvexa_leadgen.send.mailer import build_message, send_message

logger = logging.getLogger(__name__)

STATE_TIMEZONES = {
    "AL": "America/Chicago",
    "AK": "America/Anchorage",
    "AZ": "America/Phoenix",
    "AR": "America/Chicago",
    "CA": "America/Los_Angeles",
    "CO": "America/Denver",
    "CT": "America/New_York",
    "DE": "America/New_York",
    "DC": "America/New_York",
    "FL": "America/New_York",
    "GA": "America/New_York",
    "HI": "Pacific/Honolulu",
    "ID": "America/Denver",
    "IL": "America/Chicago",
    "IN": "America/New_York",
    "IA": "America/Chicago",
    "KS": "America/Chicago",
    "KY": "America/New_York",
    "LA": "America/Chicago",
    "ME": "America/New_York",
    "MD": "America/New_York",
    "MA": "America/New_York",
    "MI": "America/New_York",
    "MN": "America/Chicago",
    "MS": "America/Chicago",
    "MO": "America/Chicago",
    "MT": "America/Denver",
    "NE": "America/Chicago",
    "NV": "America/Los_Angeles",
    "NH": "America/New_York",
    "NJ": "America/New_York",
    "NM": "America/Denver",
    "NY": "America/New_York",
    "NC": "America/New_York",
    "ND": "America/Chicago",
    "OH": "America/New_York",
    "OK": "America/Chicago",
    "OR": "America/Los_Angeles",
    "PA": "America/New_York",
    "RI": "America/New_York",
    "SC": "America/New_York",
    "SD": "America/Chicago",
    "TN": "America/Chicago",
    "TX": "America/Chicago",
    "UT": "America/Denver",
    "VT": "America/New_York",
    "VA": "America/New_York",
    "WA": "America/Los_Angeles",
    "WV": "America/New_York",
    "WI": "America/Chicago",
    "WY": "America/Denver",
}
MULTI_TIMEZONE_STATES = {
    "AK": ("America/Anchorage", "America/Adak"),
    "FL": ("America/New_York", "America/Chicago"),
    "ID": ("America/Denver", "America/Los_Angeles"),
    "IN": ("America/New_York", "America/Chicago"),
    "KS": ("America/Chicago", "America/Denver"),
    "KY": ("America/New_York", "America/Chicago"),
    "MI": ("America/New_York", "America/Chicago"),
    "NE": ("America/Chicago", "America/Denver"),
    "NV": ("America/Los_Angeles", "America/Denver"),
    "ND": ("America/Chicago", "America/Denver"),
    "OR": ("America/Los_Angeles", "America/Denver"),
    "SD": ("America/Chicago", "America/Denver"),
    "TN": ("America/Chicago", "America/New_York"),
    "TX": ("America/Chicago", "America/Denver"),
}
FOLLOWUP_DAYS = {1: 3, 2: 4, 3: 4}


@dataclass(frozen=True)
class SendRun:
    """Outcome of planning or executing one bounded send run."""

    dry_run: bool
    daily_cap: int
    sent_today: int
    planned: int
    sent: int
    paused_reason: str | None = None


def _utc_datetime(value: datetime | None = None) -> datetime:
    resolved = value or datetime.now(UTC)
    if resolved.tzinfo is None:
        return resolved.replace(tzinfo=UTC)
    return resolved.astimezone(UTC)


def _sqlite_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def within_send_window(
    state: str,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> bool:
    """Return whether a lead is in the configured weekday local send window."""
    app_settings = settings or get_settings()
    state_code = (state or "").strip().upper()
    primary_timezone = STATE_TIMEZONES.get(state_code)
    if not primary_timezone:
        return False
    timezone_names = MULTI_TIMEZONE_STATES.get(state_code, (primary_timezone,))
    try:
        local_times = [
            _utc_datetime(now).astimezone(ZoneInfo(timezone_name))
            for timezone_name in timezone_names
        ]
    except ZoneInfoNotFoundError:
        logger.error("IANA timezone data unavailable for state %s", state_code)
        return False
    return all(
        local_now.weekday() < 5
        and app_settings.send_start_hour <= local_now.hour < app_settings.send_end_hour
        for local_now in local_times
    )


def daily_cap(
    database_path: Path | str | None = None,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> int:
    """Return the campaign-day cap, clamped to the system hard maximum of 50."""
    app_settings = settings or get_settings()
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        first_sent = connection.execute("SELECT MIN(sent_at) FROM sends").fetchone()[0]
    finally:
        connection.close()

    if not first_sent:
        campaign_day = 1
    else:
        started = datetime.fromisoformat(str(first_sent).replace("Z", "+00:00"))
        start_date = _utc_datetime(started).date()
        campaign_day = max(1, (_utc_datetime(now).date() - start_date).days + 1)

    if campaign_day <= 14:
        configured_cap = app_settings.daily_cap_days_1_14
    elif campaign_day <= 21:
        configured_cap = app_settings.daily_cap_days_15_21
    else:
        configured_cap = app_settings.daily_cap_day_22_onward
    return min(configured_cap, 50)


def sent_today_count(
    database_path: Path | str | None = None,
    now: datetime | None = None,
) -> int:
    """Count sent messages on the current UTC calendar day."""
    timestamp = _utc_datetime(now)
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        return int(
            connection.execute(
                "SELECT COUNT(*) FROM sends WHERE date(sent_at) = ?",
                (timestamp.date().isoformat(),),
            ).fetchone()[0]
        )
    finally:
        connection.close()


def _bounce_rate(
    database_path: Path | str | None,
    pause_rate: float,
) -> tuple[bool, float, int]:
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        sent_leads = int(
            connection.execute("SELECT COUNT(DISTINCT lead_id) FROM sends").fetchone()[
                0
            ]
        )
        bounced_leads = int(
            connection.execute(
                """
                SELECT COUNT(DISTINCT leads.id)
                FROM leads JOIN sends ON sends.lead_id = leads.id
                WHERE leads.send_status = 'bounced'
                """
            ).fetchone()[0]
        )
    finally:
        connection.close()
    rate = bounced_leads / sent_leads if sent_leads else 0.0
    return sent_leads < 20 or rate <= pause_rate, rate, sent_leads


def _targets(
    database_path: Path | str | None,
    now: datetime,
    settings: Settings,
    maximum: int,
) -> list[Any]:
    timestamp = _sqlite_timestamp(now)
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        followups = connection.execute(
            """
            SELECT * FROM leads
            WHERE send_status = 'active' AND step IN (1, 2, 3)
              AND review_status = 'approved' AND email_status = 'valid'
              AND score >= 2 AND personalized_at IS NOT NULL
              AND last_sent_at IS NOT NULL
              AND julianday(?) - julianday(last_sent_at) >=
                  CASE step WHEN 1 THEN 3 WHEN 2 THEN 4 WHEN 3 THEN 4 END
            ORDER BY last_sent_at, id
            """,
            (timestamp,),
        ).fetchall()
        new_leads = connection.execute(
            """
            SELECT * FROM leads
            WHERE send_status = 'queued' AND review_status = 'approved'
              AND email_status = 'valid' AND score >= 2
              AND personalized_at IS NOT NULL
              AND email IS NOT NULL AND email <> ''
              AND email_subject <> '' AND email_body <> ''
            ORDER BY score DESC, id
            """
        ).fetchall()
        selected: list[Any] = []
        for lead in [*followups, *new_leads]:
            if lead["send_status"] == "active" and not lead[f"followup_{lead['step']}"]:
                logger.error(
                    "Skipping lead %s: missing follow-up step %s",
                    lead["id"],
                    lead["step"],
                )
                continue
            if connection.execute(
                "SELECT 1 FROM suppression WHERE email = ?", (lead["email"],)
            ).fetchone():
                with connection:
                    connection.execute(
                        """
                        UPDATE leads SET send_status = 'unsubscribed',
                            updated_at = ? WHERE id = ?
                        """,
                        (timestamp, lead["id"]),
                    )
                continue
            if not within_send_window(lead["state"], now, settings):
                if (lead["state"] or "").strip().upper() not in STATE_TIMEZONES:
                    logger.warning(
                        "Skipping lead %s: unknown state timezone %r",
                        lead["id"],
                        lead["state"],
                    )
                continue
            selected.append(lead)
            if len(selected) >= maximum:
                break
        return selected
    finally:
        connection.close()


def _send_one(
    service: Any,
    lead_id: int,
    settings: Settings,
    database_path: Path | str | None,
    now: datetime,
) -> bool:
    """Recheck eligibility and suppression immediately before sending."""
    connection = get_connection(database_path)
    try:
        lead = connection.execute(
            "SELECT * FROM leads WHERE id = ?", (lead_id,)
        ).fetchone()
        if lead is None:
            return False
        if lead["send_status"] not in {"queued", "active"}:
            return False
        if (
            lead["review_status"] != "approved"
            or lead["email_status"] != "valid"
            or lead["score"] < 2
            or not lead["personalized_at"]
        ):
            return False

        step = lead["step"]
        if step == 0:
            subject = lead["email_subject"]
            body = lead["email_body"]
            thread_id = None
            in_reply_to = None
        elif step in FOLLOWUP_DAYS:
            if not lead["first_subject"]:
                return False
            subject = f"Re: {lead['first_subject']}"
            body = lead[f"followup_{step}"]
            thread_id = lead["thread_id"]
            in_reply_to = lead["last_message_id"]
            if not body or not thread_id or not in_reply_to:
                logger.error(
                    "Skipping lead %s: incomplete follow-up threading data",
                    lead_id,
                )
                return False
        else:
            return False

        message = build_message(
            lead["email"],
            subject,
            body,
            settings,
            in_reply_to=in_reply_to,
        )
        if connection.execute(
            "SELECT 1 FROM suppression WHERE email = ?", (lead["email"],)
        ).fetchone():
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET send_status = 'unsubscribed',
                        updated_at = ? WHERE id = ?
                    """,
                    (_sqlite_timestamp(now), lead_id),
                )
            return False

        receipt = send_message(service, message, thread_id=thread_id)
        new_step = step + 1
        new_status = "finished" if new_step >= 4 else "active"
        timestamp = _sqlite_timestamp(now)
        with connection:
            connection.execute(
                """
                UPDATE leads SET step = ?, send_status = ?, thread_id = ?,
                    last_message_id = ?, first_subject = COALESCE(first_subject, ?),
                    last_sent_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_step,
                    new_status,
                    receipt.thread_id,
                    receipt.message_id,
                    lead["email_subject"],
                    timestamp,
                    timestamp,
                    lead_id,
                ),
            )
            connection.execute(
                """
                INSERT INTO sends (lead_id, step, gmail_message_id, sent_at)
                VALUES (?, ?, ?, ?)
                """,
                (lead_id, new_step, receipt.gmail_message_id, timestamp),
            )
        return True
    finally:
        connection.close()


def send_due(
    settings: Settings | None = None,
    database_path: Path | str | None = None,
    limit: int | None = None,
    dry_run: bool | None = None,
    confirm_send: bool = False,
    service: Any | None = None,
    now: datetime | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    delay_fn: Callable[[int, int], int] = random.randint,
) -> SendRun:
    """Plan or send due approved leads with all campaign safeguards applied."""
    app_settings = settings or get_settings()
    is_dry_run = app_settings.dry_run if dry_run is None else dry_run
    if not is_dry_run and app_settings.dry_run:
        raise PermissionError("Live sending requires DRY_RUN=false")
    if not is_dry_run and not confirm_send:
        raise PermissionError("Live sending requires --confirm-send")
    if not is_dry_run and not app_settings.business_address.strip():
        raise ValueError("A real BUSINESS_ADDRESS is required for live sending")

    run_limit = limit if limit is not None else app_settings.max_per_run
    if run_limit < 1:
        raise ValueError("Send limit must be at least one")
    if run_limit > 50:
        raise ValueError("Send limit cannot exceed the hard maximum of 50")

    current_time = _utc_datetime(now)
    initialize_database(database_path)
    cap = daily_cap(database_path, current_time, app_settings)
    already_sent = sent_today_count(database_path, current_time)
    remaining = max(0, cap - already_sent)
    if remaining == 0:
        return SendRun(
            is_dry_run, cap, already_sent, 0, 0, f"Daily cap reached ({cap})"
        )

    healthy, bounce_rate, contacted = _bounce_rate(
        database_path, app_settings.bounce_pause_rate
    )
    if not healthy:
        reason = (
            f"Bounce rate {bounce_rate:.1%} exceeds "
            f"{app_settings.bounce_pause_rate:.1%} after {contacted} leads"
        )
        logger.error("PAUSED: %s", reason)
        return SendRun(is_dry_run, cap, already_sent, 0, 0, reason)

    maximum = min(run_limit, app_settings.max_per_run, remaining, 50)
    leads = _targets(database_path, current_time, app_settings, maximum)
    if is_dry_run:
        for lead in leads:
            logger.info(
                "WOULD SEND: step %s to %s (%s)",
                lead["step"] + 1,
                lead["email"],
                lead["company"],
            )
        return SendRun(is_dry_run, cap, already_sent, len(leads), 0)
    if not leads:
        return SendRun(is_dry_run, cap, already_sent, 0, 0)

    gmail_service = service if service is not None else get_gmail_service(app_settings)
    sent = 0
    for lead in leads:
        try:
            did_send = _send_one(
                gmail_service,
                int(lead["id"]),
                app_settings,
                database_path,
                current_time,
            )
        except HttpError as error:
            status = getattr(error.resp, "status", None)
            if status in {403, 429}:
                logger.error("Gmail quota/rate error (%s); stopping this run", status)
                break
            raise
        if not did_send:
            continue
        sent += 1
        logger.info("SENT: %s (%s)", lead["email"], lead["company"])
        if sent < len(leads):
            delay = delay_fn(
                app_settings.min_delay_seconds,
                app_settings.max_delay_seconds,
            )
            sleep_fn(delay)

    return SendRun(is_dry_run, cap, already_sent, len(leads), sent)


def main() -> None:
    """Run a bounded sender job from the command line."""
    parser = argparse.ArgumentParser(description="Send due approved lead emails")
    parser.add_argument("--dry-run", action="store_true", help="force a no-send run")
    parser.add_argument("--limit", type=int, help="maximum emails to process")
    parser.add_argument(
        "--confirm-send",
        action="store_true",
        help="required in addition to DRY_RUN=false for real sends",
    )
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = send_due(
        limit=arguments.limit,
        dry_run=True if arguments.dry_run else None,
        confirm_send=arguments.confirm_send,
    )
    if result.paused_reason:
        print(f"PAUSED: {result.paused_reason}")
    else:
        action = "Would send" if result.dry_run else "Sent"
        print(
            f"{action} {result.sent if not result.dry_run else result.planned}; "
            f"daily cap {result.daily_cap}, already sent {result.sent_today}"
        )


if __name__ == "__main__":
    main()
