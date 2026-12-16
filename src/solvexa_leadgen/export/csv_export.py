"""Date-stamped CSV exports for pipeline review and sender import."""

import csv
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from solvexa_leadgen.db import get_connection, initialize_database

READY_TO_SEND_COLUMNS = (
    "first_name",
    "last_name",
    "title",
    "company",
    "email",
    "linkedin_url",
    "city",
    "state",
    "website",
    "triggers",
    "score",
    "problem_summary",
    "email_subject",
    "email_body",
    "followup_1",
    "followup_2",
    "followup_3",
)
LEAD_EXPORT_COLUMNS = (
    "id",
    "company",
    "website",
    "domain",
    "city",
    "state",
    "first_name",
    "last_name",
    "title",
    "email",
    "email_status",
    "email_source",
    "verification_source",
    "linkedin_url",
    "source",
    "contact_source",
    "linkedin_source",
    "source_timestamp",
    "discovered_at",
    "enriched_at",
    "verified_at",
    "pagespeed_mobile",
    "triggers",
    "score",
    "recent_activity",
    "problem_summary",
    "review_status",
    "send_status",
)


@dataclass(frozen=True)
class ExportFiles:
    """Paths of the CSV files produced for a single export date."""

    raw_leads: Path
    verified_leads: Path
    ready_to_send: Path


def _csv_row(record: Any) -> dict[str, str | int]:
    row = {key: record[key] for key in LEAD_EXPORT_COLUMNS}
    row["triggers"] = "|".join(json.loads(record["triggers"] or "[]"))
    return {key: "" if value is None else value for key, value in row.items()}


def _write_csv(
    path: Path,
    columns: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=columns,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


def export_csvs(
    exports_root: Path | str = "exports",
    database_path: Path | str | None = None,
    export_date: date | None = None,
) -> ExportFiles:
    """Write raw, verified, and approved-ready CSVs for the selected date."""
    initialize_database(database_path)
    export_dir = Path(exports_root) / (export_date or date.today()).isoformat()
    export_dir.mkdir(parents=True, exist_ok=True)

    connection = get_connection(database_path)
    try:
        raw_records = connection.execute(
            f"SELECT {', '.join(LEAD_EXPORT_COLUMNS)} FROM leads ORDER BY id"
        ).fetchall()
        verified_records = connection.execute(
            f"""
            SELECT {", ".join(LEAD_EXPORT_COLUMNS)} FROM leads
            WHERE email_status = 'valid' ORDER BY id
            """
        ).fetchall()
        ready_records = connection.execute(
            """
            SELECT first_name, last_name, title, company, email, linkedin_url,
                   city, state, website, triggers, score, problem_summary,
                   email_subject, email_body, followup_1, followup_2, followup_3
            FROM leads
            WHERE email_status = 'valid' AND score >= 2
              AND review_status = 'approved'
            ORDER BY score DESC, id
            """
        ).fetchall()
    finally:
        connection.close()

    files = ExportFiles(
        raw_leads=export_dir / "raw_leads.csv",
        verified_leads=export_dir / "verified_leads.csv",
        ready_to_send=export_dir / "ready_to_send.csv",
    )
    _write_csv(
        files.raw_leads, LEAD_EXPORT_COLUMNS, [_csv_row(row) for row in raw_records]
    )
    _write_csv(
        files.verified_leads,
        LEAD_EXPORT_COLUMNS,
        [_csv_row(row) for row in verified_records],
    )
    _write_csv(
        files.ready_to_send,
        READY_TO_SEND_COLUMNS,
        [
            {
                **dict(row),
                "triggers": "|".join(json.loads(row["triggers"] or "[]")),
            }
            for row in ready_records
        ],
    )
    return files
