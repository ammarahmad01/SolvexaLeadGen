import sqlite3
from pathlib import Path

from solvexa_leadgen.db import (
    current_schema_version,
    get_connection,
    initialize_database,
)


def test_migrations_create_merged_schema_and_are_idempotent(tmp_path: Path) -> None:
    database_path = tmp_path / "data" / "test.db"

    assert initialize_database(database_path) == 5
    assert current_schema_version(database_path) == 5
    assert initialize_database(database_path) == 5

    connection = get_connection(database_path)
    try:
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        lead_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(leads)")
        }
    finally:
        connection.close()

    expected_tables = {
        "leads",
        "suppression",
        "sends",
        "audit_findings",
        "pipeline_events",
    }
    assert expected_tables <= tables
    assert {
        "source",
        "email_status",
        "triggers",
        "review_status",
        "send_status",
        "personalized_at",
        "contact_source",
        "email_source",
        "linkedin_source",
        "verification_source",
    } <= lead_columns


def test_unique_domain_and_email_and_send_foreign_key(tmp_path: Path) -> None:
    database_path = tmp_path / "test.db"
    initialize_database(database_path)

    connection = get_connection(database_path)
    try:
        connection.execute(
            "INSERT INTO leads (company, domain, email) VALUES (?, ?, ?)",
            ("Example Realty", "example.com", "owner@example.com"),
        )
        connection.commit()

        for domain, email in (
            ("example.com", "other@example.com"),
            ("other.com", "owner@example.com"),
        ):
            try:
                connection.execute(
                    "INSERT INTO leads (company, domain, email) VALUES (?, ?, ?)",
                    ("Another Realty", domain, email),
                )
            except sqlite3.IntegrityError:
                connection.rollback()
            else:
                raise AssertionError("duplicate domain or email was accepted")

        try:
            connection.execute(
                "INSERT INTO sends (lead_id, step) VALUES (?, ?)", (999, 1)
            )
        except sqlite3.IntegrityError:
            connection.rollback()
        else:
            raise AssertionError("send without an existing lead was accepted")
    finally:
        connection.close()


def test_uninitialized_database_has_version_zero(tmp_path: Path) -> None:
    assert current_schema_version(tmp_path / "not-created.db") == 0
