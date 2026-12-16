import csv
from datetime import date
from pathlib import Path

from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.export.csv_export import (
    READY_TO_SEND_COLUMNS,
    export_csvs,
)


def test_exports_are_date_stamped_and_ready_columns_exact(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "export.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        connection.executemany(
            """
            INSERT INTO leads
                (company, first_name, title, email, email_status, website,
                 triggers, score, problem_summary, email_subject, email_body,
                 followup_1, followup_2, followup_3, review_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "Approved Realty",
                    "Casey",
                    "Owner",
                    "casey@approved.example",
                    "valid",
                    "https://approved.example",
                    '["no_chat", "slow_mobile"]',
                    3,
                    "I noticed a missing chat tool",
                    "A question",
                    "Hello Casey",
                    "Follow-up one",
                    "Follow-up two",
                    "Follow-up three",
                    "approved",
                ),
                (
                    "Pending Realty",
                    "Pat",
                    "Broker",
                    "pat@pending.example",
                    "valid",
                    "https://pending.example",
                    '["no_booking"]',
                    2,
                    "I noticed no booking tool",
                    "A question",
                    "Hello Pat",
                    "",
                    "",
                    "",
                    "pending",
                ),
                (
                    "Invalid Realty",
                    "Lee",
                    "Owner",
                    "lee@invalid.example",
                    "invalid",
                    "https://invalid.example",
                    "[]",
                    5,
                    "",
                    "A question",
                    "Hello Lee",
                    "",
                    "",
                    "",
                    "approved",
                ),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    files = export_csvs(tmp_path / "exports", database_path, date(2026, 12, 1))

    assert files.raw_leads.parent == tmp_path / "exports" / "2026-12-01"
    assert files.raw_leads.exists()
    assert files.verified_leads.exists()
    assert files.ready_to_send.exists()
    with files.raw_leads.open(encoding="utf-8-sig", newline="") as file:
        assert len(list(csv.DictReader(file))) == 3
    with files.verified_leads.open(encoding="utf-8-sig", newline="") as file:
        assert {row["company"] for row in csv.DictReader(file)} == {
            "Approved Realty",
            "Pending Realty",
        }
    with files.ready_to_send.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        assert tuple(reader.fieldnames or ()) == READY_TO_SEND_COLUMNS
    assert len(rows) == 1
    assert rows[0]["company"] == "Approved Realty"
    assert rows[0]["triggers"] == "no_chat|slow_mobile"
    assert rows[0]["followup_3"] == "Follow-up three"


def test_ready_export_is_header_only_without_approved_leads(tmp_path: Path) -> None:
    database_path = tmp_path / "empty.db"
    initialize_database(database_path)

    files = export_csvs(tmp_path / "exports", database_path, date(2026, 12, 1))

    with files.ready_to_send.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        assert tuple(reader.fieldnames or ()) == READY_TO_SEND_COLUMNS
        assert list(reader) == []
