"""Database orchestration for website audits."""

import json
from datetime import UTC, datetime
from pathlib import Path

from solvexa_leadgen.audit.site_checks import WebsiteAuditor
from solvexa_leadgen.db import get_connection, initialize_database


def audit_leads(
    auditor: WebsiteAuditor,
    database_path: Path | str | None = None,
) -> int:
    """Audit stored agency websites and persist findings and trigger tags."""
    initialize_database(database_path)
    connection = get_connection(database_path)
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        leads = connection.execute(
            """
            SELECT id, website FROM leads
            WHERE website <> '' ORDER BY id
            """
        ).fetchall()
        for lead in leads:
            result = auditor.audit(lead["website"])
            with connection:
                connection.execute(
                    "DELETE FROM audit_findings WHERE lead_id = ?", (lead["id"],)
                )
                connection.executemany(
                    """
                    INSERT INTO audit_findings
                        (lead_id, check_name, observed, value, details, observed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            lead["id"],
                            finding.check_name,
                            int(finding.observed),
                            finding.value,
                            finding.details,
                            timestamp,
                        )
                        for finding in result.findings
                    ],
                )
                connection.execute(
                    """
                    UPDATE leads SET pagespeed_mobile = ?, triggers = ?,
                        problem_summary = ?, audited_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        result.pagespeed_mobile,
                        json.dumps(result.triggers),
                        result.problem_summary,
                        timestamp,
                        timestamp,
                        lead["id"],
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'audit', 'completed', ?)
                    """,
                    (lead["id"], result.problem_summary),
                )
        return len(leads)
    finally:
        connection.close()
