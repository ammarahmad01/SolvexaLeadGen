"""Pipeline and outreach statistics shared by the CLI and dashboard."""

from dataclasses import dataclass
from pathlib import Path

from solvexa_leadgen.db import get_connection, initialize_database


@dataclass(frozen=True)
class ReportStats:
    """Aggregated pipeline counts and delivery rates."""

    leads_found: int
    verified: int
    approved: int
    contacted: int
    emails_sent: int
    replied: int
    bounced: int
    opted_out: int
    reply_rate: float
    bounce_rate: float
    opt_out_rate: float


def get_report_stats(database_path: Path | str | None = None) -> ReportStats:
    """Read lead and sender metrics from the shared SQLite database."""
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        counts = connection.execute(
            """
            SELECT COUNT(*) AS leads_found,
                SUM(CASE WHEN email_status = 'valid' THEN 1 ELSE 0 END) AS verified,
                SUM(CASE WHEN review_status = 'approved' THEN 1 ELSE 0 END) AS approved,
                SUM(CASE WHEN send_status IN
                    ('active', 'finished', 'replied', 'bounced', 'unsubscribed')
                    THEN 1 ELSE 0 END) AS contacted,
                SUM(CASE WHEN send_status = 'replied' THEN 1 ELSE 0 END) AS replied,
                SUM(CASE WHEN send_status = 'bounced' THEN 1 ELSE 0 END) AS bounced,
                SUM(CASE WHEN send_status = 'unsubscribed' THEN 1 ELSE 0 END)
                    AS opted_out
            FROM leads
            """
        ).fetchone()
        emails_sent = int(
            connection.execute("SELECT COUNT(*) FROM sends").fetchone()[0]
        )
    finally:
        connection.close()

    contacted = int(counts["contacted"] or 0)
    replied = int(counts["replied"] or 0)
    bounced = int(counts["bounced"] or 0)
    opted_out = int(counts["opted_out"] or 0)
    denominator = contacted or 1
    return ReportStats(
        leads_found=int(counts["leads_found"] or 0),
        verified=int(counts["verified"] or 0),
        approved=int(counts["approved"] or 0),
        contacted=contacted,
        emails_sent=emails_sent,
        replied=replied,
        bounced=bounced,
        opted_out=opted_out,
        reply_rate=replied / denominator,
        bounce_rate=bounced / denominator,
        opt_out_rate=opted_out / denominator,
    )
