"""Database orchestration for email verification."""

from datetime import UTC, datetime
from pathlib import Path

from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.verify.email_verify import EmailVerifier


def verify_leads(
    verifier: EmailVerifier,
    database_path: Path | str | None = None,
) -> int:
    """Verify all stored email addresses and persist normalized outcomes."""
    initialize_database(database_path)
    connection = get_connection(database_path)
    verified = 0
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        leads = connection.execute("SELECT id, email FROM leads ORDER BY id").fetchall()
        for lead in leads:
            email = (lead["email"] or "").strip()
            result = verifier.verify(email)
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET email_status = ?, verification_source = ?,
                        verified_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        result.status,
                        result.source,
                        timestamp,
                        timestamp,
                        lead["id"],
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'verification', ?, ?)
                    """,
                    (
                        lead["id"],
                        result.status,
                        f"{result.provider_status}:{result.detail}",
                    ),
                )
            verified += 1
    finally:
        connection.close()
    return verified
