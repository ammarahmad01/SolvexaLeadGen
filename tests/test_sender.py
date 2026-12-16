import base64
import csv
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import httplib2
import pytest
from googleapiclient.errors import HttpError

from solvexa_leadgen.config import Settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.export.csv_export import export_csvs
from solvexa_leadgen.send.import_csv import import_ready_to_send
from solvexa_leadgen.send.mailer import build_message, send_message
from solvexa_leadgen.send.replies import check_threads, inbox_optouts
from solvexa_leadgen.send.sender import (
    daily_cap,
    send_due,
    sent_today_count,
    within_send_window,
)

_NOW = datetime(2026, 1, 12, 18, 0, tzinfo=UTC)
_ADDRESS = "123 Cedar Avenue, Austin, TX 78701"


def _settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        business_address=_ADDRESS,
        **overrides,
    )


def _insert_lead(
    database_path: Path,
    *,
    email: str = "maya@cedarhouserealty.com",
    state: str = "TX",
    send_status: str = "queued",
    step: int = 0,
    last_sent_at: str | None = None,
    first_subject: str = "Quick question for Cedar House Realty",
) -> int:
    initialize_database(database_path)
    connection = get_connection(database_path)
    domain = f"{email.partition('@')[0]}.example"
    try:
        cursor = connection.execute(
            """
            INSERT INTO leads
                (company, website, domain, city, state, first_name, last_name,
                 title, email, linkedin_url, score, email_status, triggers,
                 problem_summary, email_subject, email_body, followup_1,
                 followup_2, followup_3, review_status, send_status, step,
                 thread_id, last_message_id, first_subject, last_sent_at,
                 personalized_at)
            VALUES
                ('Cedar House Realty', ?, ?, 'Austin', ?, 'Maya', 'Bennett',
                 'Broker', ?, '', 4, 'valid', '["slow_mobile"]',
                 'slow_mobile', 'Quick question for Cedar House Realty',
                 'Hi Maya,\\n\\nI noticed the mobile PageSpeed score was 38/100.',
                 'Would it be useful if I sent a short overview?',
                 'Is improving the inquiry experience a priority for your team?',
                 'Should I close the loop, or would a brief conversation help?',
                 'approved', ?, ?, 'thread-original', '<original@example.com>',
                 ?, ?, CURRENT_TIMESTAMP)
            """,
            (
                f"https://{domain}",
                domain,
                state,
                email,
                send_status,
                step,
                first_subject,
                last_sent_at,
            ),
        )
        lead_id = int(cursor.lastrowid)
        connection.commit()
        return lead_id
    finally:
        connection.close()


def _add_send(
    database_path: Path,
    lead_id: int,
    sent_at: datetime,
    step: int = 1,
) -> None:
    connection = get_connection(database_path)
    try:
        message_number = connection.execute("SELECT COUNT(*) FROM sends").fetchone()[0]
        connection.execute(
            """
            INSERT INTO sends (lead_id, step, gmail_message_id, sent_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                lead_id,
                step,
                f"gmail-{lead_id}-{step}-{message_number}",
                sent_at.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        connection.commit()
    finally:
        connection.close()


class _Request:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value

    def execute(self) -> dict[str, Any]:
        return self.value


class _Messages:
    def __init__(self, service: "_FakeGmail") -> None:
        self.service = service

    def send(self, userId: str, body: dict[str, str]) -> _Request:
        raw = base64.urlsafe_b64decode(body["raw"])
        message = BytesParser(policy=policy.default).parsebytes(raw)
        message_number = len(self.service.sent) + 1
        message_id = f"gmail-{message_number}"
        thread_id = body.get("threadId", f"thread-{message_number}")
        self.service.sent.append((message, thread_id))
        self.service.metadata[message_id] = message["Message-ID"]
        return _Request({"id": message_id, "threadId": thread_id})

    def get(
        self,
        userId: str,
        id: str,
        format: str,
        metadataHeaders: list[str] | None = None,
    ) -> _Request:
        if self.service.fail_metadata:
            response = httplib2.Response({"status": "500"})
            raise HttpError(response, b"metadata unavailable")
        if id in self.service.inbox_messages:
            return _Request(self.service.inbox_messages[id])
        return _Request(
            {
                "payload": {
                    "headers": [
                        {"name": "Message-ID", "value": self.service.metadata[id]}
                    ]
                }
            }
        )

    def list(self, **arguments: str) -> _Request:
        token = arguments.get("pageToken")
        return _Request(self.service.inbox_pages.get(token, {"messages": []}))


class _Threads:
    def __init__(self, service: "_FakeGmail") -> None:
        self.service = service

    def get(self, userId: str, id: str, format: str) -> _Request:
        return _Request(self.service.threads[id])


class _Users:
    def __init__(self, service: "_FakeGmail") -> None:
        self.service = service

    def messages(self) -> _Messages:
        return _Messages(self.service)

    def threads(self) -> _Threads:
        return _Threads(self.service)


class _FakeGmail:
    def __init__(self) -> None:
        self.sent: list[tuple[Any, str]] = []
        self.metadata: dict[str, str] = {}
        self.threads: dict[str, dict[str, Any]] = {}
        self.inbox_pages: dict[str | None, dict[str, Any]] = {}
        self.inbox_messages: dict[str, dict[str, Any]] = {}
        self.fail_metadata = False

    def users(self) -> _Users:
        return _Users(self)


def _gmail_message(
    sender: str,
    body: str,
    subject: str = "Re: Quick question",
    internal_date: int = 100,
) -> dict[str, Any]:
    encoded = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return {
        "internalDate": str(internal_date),
        "snippet": body[:80],
        "payload": {
            "mimeType": "text/plain",
            "body": {"data": encoded},
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ],
        },
    }


def test_daily_cap_ramp_and_utc_sent_count(tmp_path: Path) -> None:
    database_path = tmp_path / "cap.db"
    first_lead = _insert_lead(database_path)
    _add_send(database_path, first_lead, datetime(2026, 1, 1, 16, tzinfo=UTC))
    _add_send(database_path, first_lead, datetime(2026, 1, 12, 14, tzinfo=UTC), step=2)

    assert daily_cap(database_path, datetime(2026, 1, 14, 12, tzinfo=UTC)) == 25
    assert daily_cap(database_path, datetime(2026, 1, 15, 12, tzinfo=UTC)) == 35
    assert daily_cap(database_path, datetime(2026, 1, 22, 12, tzinfo=UTC)) == 45
    assert sent_today_count(database_path, datetime(2026, 1, 12, 22, tzinfo=UTC)) == 1


def test_send_window_uses_state_timezone_and_weekdays() -> None:
    monday_morning = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)
    central_morning = datetime(2026, 3, 2, 16, 0, tzinfo=UTC)
    saturday = datetime(2026, 3, 7, 16, 0, tzinfo=UTC)

    assert within_send_window("NY", monday_morning)
    assert not within_send_window("CA", monday_morning)
    assert not within_send_window("TX", monday_morning)
    assert within_send_window("TX", central_morning)
    assert not within_send_window("NY", saturday)
    assert not within_send_window("XX", monday_morning)


def test_followup_waits_three_days_and_is_selected_before_new_leads(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "followup.db"
    due_id = _insert_lead(
        database_path,
        send_status="active",
        step=1,
        last_sent_at="2026-01-09 18:00:00",
    )
    new_id = _insert_lead(
        database_path,
        email="new@cedarhouserealty.com",
    )
    result = send_due(
        settings=_settings(),
        database_path=database_path,
        dry_run=True,
        limit=1,
        now=_NOW,
    )

    assert result.planned == 1
    connection = get_connection(database_path)
    try:
        due = connection.execute(
            "SELECT id FROM leads WHERE id = ?", (due_id,)
        ).fetchone()
        new = connection.execute(
            "SELECT id FROM leads WHERE id = ?", (new_id,)
        ).fetchone()
    finally:
        connection.close()
    assert due["id"] == due_id
    assert new["id"] == new_id


def test_followup_is_not_due_before_three_full_days(tmp_path: Path) -> None:
    database_path = tmp_path / "not-due.db"
    _insert_lead(
        database_path,
        send_status="active",
        step=1,
        last_sent_at="2026-01-09 18:00:01",
    )

    result = send_due(
        settings=_settings(),
        database_path=database_path,
        dry_run=True,
        now=_NOW,
    )

    assert result.planned == 0


def test_live_send_requires_both_configuration_and_explicit_confirmation(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "guard.db"
    with pytest.raises(PermissionError, match="DRY_RUN=false"):
        send_due(
            settings=_settings(dry_run=True),
            database_path=database_path,
            dry_run=False,
            confirm_send=True,
            now=_NOW,
        )
    with pytest.raises(PermissionError, match="--confirm-send"):
        send_due(
            settings=_settings(dry_run=False),
            database_path=database_path,
            now=_NOW,
        )
    with pytest.raises(ValueError, match="BUSINESS_ADDRESS"):
        send_due(
            settings=Settings(_env_file=None, dry_run=False),
            database_path=database_path,
            confirm_send=True,
            now=_NOW,
        )


def test_dry_run_does_not_authenticate_or_send(tmp_path: Path) -> None:
    database_path = tmp_path / "dry-run.db"
    _insert_lead(database_path)
    result = send_due(
        settings=_settings(),
        database_path=database_path,
        now=_NOW,
    )

    assert result.dry_run
    assert result.planned == 1
    assert result.sent == 0


def test_live_send_adds_footer_and_persists_thread_state(tmp_path: Path) -> None:
    database_path = tmp_path / "send.db"
    lead_id = _insert_lead(database_path)
    service = _FakeGmail()
    result = send_due(
        settings=_settings(dry_run=False, max_per_run=1),
        database_path=database_path,
        confirm_send=True,
        service=service,
        now=_NOW,
        sleep_fn=lambda _: None,
    )

    assert result.sent == 1
    message, thread_id = service.sent[0]
    assert message.get_content_type() == "text/plain"
    assert message["List-Unsubscribe"].startswith("<mailto:")
    assert "123 Cedar Avenue" in message.get_content()
    assert message["To"] == "maya@cedarhouserealty.com"
    assert thread_id == "thread-1"
    connection = get_connection(database_path)
    try:
        lead = connection.execute(
            """
            SELECT step, send_status, thread_id, last_message_id
            FROM leads WHERE id = ?
            """,
            (lead_id,),
        ).fetchone()
        sent = connection.execute(
            "SELECT COUNT(*) FROM sends WHERE lead_id = ?", (lead_id,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert lead["step"] == 1
    assert lead["send_status"] == "active"
    assert lead["thread_id"] == "thread-1"
    assert lead["last_message_id"] == message["Message-ID"]
    assert sent == 1


def test_sender_enforces_daily_cap_and_random_delay_between_messages(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "delay-cap.db"
    _insert_lead(database_path, email="first@cedarhouserealty.com")
    _insert_lead(database_path, email="second@cedarhouserealty.com")
    service = _FakeGmail()
    delays: list[float] = []
    ranges: list[tuple[int, int]] = []

    def choose_delay(minimum: int, maximum: int) -> int:
        ranges.append((minimum, maximum))
        return minimum

    result = send_due(
        settings=_settings(dry_run=False, max_per_run=2),
        database_path=database_path,
        limit=2,
        confirm_send=True,
        service=service,
        now=_NOW,
        sleep_fn=delays.append,
        delay_fn=choose_delay,
    )

    assert result.sent == 2
    assert ranges == [(60, 180)]
    assert delays == [60]

    full_day_path = tmp_path / "full-day.db"
    lead_id = _insert_lead(full_day_path)
    for index in range(25):
        _add_send(full_day_path, lead_id, _NOW, step=(index % 4) + 1)
    blocked = send_due(
        settings=_settings(),
        database_path=full_day_path,
        now=_NOW,
    )
    assert blocked.planned == 0
    assert blocked.paused_reason == "Daily cap reached (25)"


def test_followup_uses_thread_id_and_reply_headers(tmp_path: Path) -> None:
    database_path = tmp_path / "threading.db"
    lead_id = _insert_lead(
        database_path,
        send_status="active",
        step=1,
        last_sent_at="2026-01-09 18:00:00",
    )
    service = _FakeGmail()
    result = send_due(
        settings=_settings(dry_run=False, max_per_run=1),
        database_path=database_path,
        confirm_send=True,
        service=service,
        now=_NOW,
        sleep_fn=lambda _: None,
    )

    assert result.sent == 1
    message, thread_id = service.sent[0]
    assert thread_id == "thread-original"
    assert message["Subject"] == "Re: Quick question for Cedar House Realty"
    assert message["In-Reply-To"] == "<original@example.com>"
    assert message["References"] == "<original@example.com>"
    connection = get_connection(database_path)
    try:
        row = connection.execute(
            "SELECT step, send_status FROM leads WHERE id = ?", (lead_id,)
        ).fetchone()
    finally:
        connection.close()
    assert row["step"] == 2
    assert row["send_status"] == "active"


def test_suppressed_lead_is_not_planned_or_sent(tmp_path: Path) -> None:
    database_path = tmp_path / "suppressed.db"
    lead_id = _insert_lead(database_path, email="MAYA@cedarhouserealty.com")
    connection = get_connection(database_path)
    try:
        connection.execute(
            "INSERT INTO suppression (email, reason) VALUES (?, 'previous opt-out')",
            ("maya@cedarhouserealty.com",),
        )
        connection.commit()
    finally:
        connection.close()

    result = send_due(
        settings=_settings(),
        database_path=database_path,
        now=_NOW,
    )

    assert result.planned == 0
    connection = get_connection(database_path)
    try:
        status = connection.execute(
            "SELECT send_status FROM leads WHERE id = ?", (lead_id,)
        ).fetchone()["send_status"]
    finally:
        connection.close()
    assert status == "unsubscribed"


def test_bounce_rate_over_five_percent_pauses_after_twenty_leads(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "bounce-rate.db"
    ids = [
        _insert_lead(
            database_path,
            email=f"lead-{index}@cedarhouserealty.com",
            send_status="bounced" if index < 2 else "finished",
            step=1,
        )
        for index in range(20)
    ]
    for lead_id in ids:
        _add_send(database_path, lead_id, _NOW)

    result = send_due(
        settings=_settings(),
        database_path=database_path,
        now=_NOW,
    )

    assert result.paused_reason is not None
    assert "10.0%" in result.paused_reason
    assert result.planned == 0


def test_message_builder_enforces_plain_text_footer_and_thread_headers() -> None:
    settings = _settings()
    message = build_message(
        "maya@cedarhouserealty.com",
        "Re: Question",
        "A short follow-up.",
        settings,
        in_reply_to="<previous@example.com>",
    )

    assert message.get_content_type() == "text/plain"
    assert "123 Cedar Avenue" in message.get_content()
    assert "no thanks" in message.get_content()
    assert message["In-Reply-To"] == "<previous@example.com>"
    assert message["References"] == "<previous@example.com>"

    with pytest.raises(ValueError, match="one link"):
        build_message(
            "maya@cedarhouserealty.com",
            "Question",
            "Visit https://one.example and https://two.example",
            settings,
        )


def test_send_message_returns_gmail_and_rfc_thread_ids() -> None:
    service = _FakeGmail()
    message = build_message(
        "maya@cedarhouserealty.com",
        "Question",
        "A brief note.",
        _settings(),
    )

    receipt = send_message(service, message)

    assert receipt.gmail_message_id == "gmail-1"
    assert receipt.thread_id == "thread-1"
    assert receipt.message_id == message["Message-ID"]


def test_sent_message_is_trackable_if_metadata_lookup_fails(caplog: Any) -> None:
    service = _FakeGmail()
    service.fail_metadata = True
    message = build_message(
        "maya@cedarhouserealty.com",
        "Question",
        "A brief note.",
        _settings(),
    )

    receipt = send_message(service, message)

    assert receipt.gmail_message_id == "gmail-1"
    assert receipt.message_id == message["Message-ID"]
    assert "Message gmail-1 sent" in caplog.text


@pytest.mark.parametrize(
    ("sender", "body", "expected_status", "expected_suppressions"),
    [
        (
            "Maya Bennett <maya@cedarhouserealty.com>",
            "Thanks for reaching out.",
            "replied",
            0,
        ),
        (
            "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
            "Delivery failed.",
            "bounced",
            1,
        ),
        (
            "Maya Bennett <maya@cedarhouserealty.com>",
            "Please remove me.\n\n> Not interested? Reply no thanks.",
            "unsubscribed",
            1,
        ),
    ],
)
def test_thread_replies_bounces_and_optouts_stop_sequences(
    tmp_path: Path,
    sender: str,
    body: str,
    expected_status: str,
    expected_suppressions: int,
) -> None:
    database_path = tmp_path / f"{expected_status}.db"
    lead_id = _insert_lead(
        database_path,
        send_status="active",
        step=1,
        last_sent_at="2026-01-09 18:00:00",
    )
    service = _FakeGmail()
    service.threads["thread-original"] = {
        "messages": [
            _gmail_message("Solvexa <info.solvexa@gmail.com>", "Original message."),
            _gmail_message(sender, body, internal_date=200),
        ]
    }

    result = check_threads(
        service,
        database_path,
        sender_email="info.solvexa@gmail.com",
    )

    assert (
        result.bounces
        if expected_status == "bounced"
        else result.opt_outs
        if expected_status == "unsubscribed"
        else result.replies
    ) == 1
    connection = get_connection(database_path)
    try:
        status = connection.execute(
            "SELECT send_status FROM leads WHERE id = ?", (lead_id,)
        ).fetchone()["send_status"]
        suppressions = connection.execute(
            "SELECT COUNT(*) FROM suppression"
        ).fetchone()[0]
    finally:
        connection.close()
    assert status == expected_status
    assert suppressions == expected_suppressions


def test_inbox_optout_search_handles_pagination(tmp_path: Path) -> None:
    database_path = tmp_path / "inbox-optout.db"
    lead_id = _insert_lead(database_path, send_status="active", step=1)
    service = _FakeGmail()
    service.inbox_pages = {
        None: {"messages": [{"id": "optout-1"}], "nextPageToken": "next"},
        "next": {"messages": [{"id": "optout-2"}]},
    }
    service.inbox_messages = {
        message_id: {
            "id": message_id,
            "payload": {
                "mimeType": "text/plain",
                "body": {
                    "data": base64.urlsafe_b64encode(b"Please unsubscribe me.").decode()
                },
                "headers": [
                    {
                        "name": "From",
                        "value": "Maya Bennett <maya@cedarhouserealty.com>",
                    }
                ],
            },
        }
        for message_id in ("optout-1", "optout-2")
    }

    processed = inbox_optouts(
        service,
        database_path,
        sender_email="info.solvexa@gmail.com",
    )

    assert processed == 1
    connection = get_connection(database_path)
    try:
        lead = connection.execute(
            "SELECT send_status FROM leads WHERE id = ?", (lead_id,)
        ).fetchone()
        count = connection.execute("SELECT COUNT(*) FROM suppression").fetchone()[0]
    finally:
        connection.close()
    assert lead["send_status"] == "unsubscribed"
    assert count == 1


def test_real_reply_sends_optional_internal_alert(tmp_path: Path) -> None:
    database_path = tmp_path / "reply-alert.db"
    _insert_lead(
        database_path,
        send_status="active",
        step=1,
        last_sent_at="2026-01-09 18:00:00",
    )
    service = _FakeGmail()
    service.threads["thread-original"] = {
        "messages": [
            _gmail_message(
                "Maya Bennett <maya@cedarhouserealty.com>",
                "Could you send more details?",
                internal_date=200,
            )
        ]
    }

    result = check_threads(
        service,
        database_path,
        settings=_settings(alert_email="alerts@solvexa.example"),
    )

    assert result.replies == 1
    assert result.alerts_sent == 1
    assert result.alert_failures == 0
    alert, _thread_id = service.sent[0]
    assert alert["To"] == "alerts@solvexa.example"
    assert alert["Subject"] == "New lead reply received"
    assert "maya@cedarhouserealty.com" in alert.get_content()
    assert "Could you send more details?" in alert.get_content()


def test_import_csv_only_accepts_unchanged_approved_ready_rows(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "import.db"
    _insert_lead(database_path)
    files = export_csvs(tmp_path / "exports", database_path)

    summary = import_ready_to_send(files.ready_to_send, database_path)
    assert summary.queued == 1
    assert summary.skipped == 0

    with files.ready_to_send.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        columns = reader.fieldnames
    rows[0]["email_body"] += "\n\nA different, unreviewed claim."
    with files.ready_to_send.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)

    modified_summary = import_ready_to_send(files.ready_to_send, database_path)
    assert modified_summary.queued == 0
    assert modified_summary.skipped == 1


def test_import_rejects_noncanonical_csv_columns(tmp_path: Path) -> None:
    csv_path = tmp_path / "wrong.csv"
    csv_path.write_text("email,email_body\n", encoding="utf-8")

    with pytest.raises(ValueError, match="columns"):
        import_ready_to_send(csv_path, tmp_path / "wrong.db")
