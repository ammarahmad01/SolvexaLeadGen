"""Validate ready-to-send CSV rows against approved database records."""

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path

from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.export.csv_export import READY_TO_SEND_COLUMNS

_PLACEHOLDER_RE = re.compile(r"\[[A-Za-z _]+\]")


@dataclass(frozen=True)
class ImportSummary:
    """Counts for rows accepted into, or skipped by, the shared sender queue."""

    queued: int
    skipped: int


def import_ready_to_send(
    csv_path: Path | str,
    database_path: Path | str | None = None,
) -> ImportSummary:
    """Accept only unchanged, approved export rows already in the shared database."""
    initialize_database(database_path)
    queued = 0
    skipped = 0
    seen_emails: set[str] = set()

    with Path(csv_path).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if tuple(reader.fieldnames or ()) != READY_TO_SEND_COLUMNS:
            raise ValueError("CSV columns do not match ready_to_send.csv")

        connection = get_connection(database_path)
        try:
            for row in reader:
                email = (row.get("email") or "").strip().casefold()
                if (
                    not email
                    or email in seen_emails
                    or not row.get("email_subject", "").strip()
                    or not row.get("email_body", "").strip()
                    or _PLACEHOLDER_RE.search(
                        row.get("email_subject", "") + row.get("email_body", "")
                    )
                ):
                    skipped += 1
                    continue
                seen_emails.add(email)
                lead = connection.execute(
                    """
                    SELECT * FROM leads
                    WHERE lower(email) = ?
                    """,
                    (email,),
                ).fetchone()
                if (
                    lead is None
                    or lead["email_status"] != "valid"
                    or lead["review_status"] != "approved"
                    or lead["score"] < 2
                    or lead["personalized_at"] is None
                    or lead["send_status"] != "queued"
                    or lead["step"] != 0
                    or connection.execute(
                        "SELECT 1 FROM suppression WHERE email = ?", (email,)
                    ).fetchone()
                    is not None
                ):
                    skipped += 1
                    continue

                expected_triggers = "|".join(json.loads(lead["triggers"] or "[]"))
                expected = {
                    "first_name": lead["first_name"],
                    "last_name": lead["last_name"],
                    "title": lead["title"],
                    "company": lead["company"],
                    "email": lead["email"],
                    "linkedin_url": lead["linkedin_url"],
                    "city": lead["city"],
                    "state": lead["state"],
                    "website": lead["website"],
                    "triggers": expected_triggers,
                    "score": str(lead["score"]),
                    "problem_summary": lead["problem_summary"],
                    "email_subject": lead["email_subject"],
                    "email_body": lead["email_body"],
                    "followup_1": lead["followup_1"],
                    "followup_2": lead["followup_2"],
                    "followup_3": lead["followup_3"],
                }
                if any(
                    (row.get(key) or "") != str(value or "")
                    for key, value in expected.items()
                ):
                    skipped += 1
                    continue
                queued += 1
        finally:
            connection.close()

    return ImportSummary(queued=queued, skipped=skipped)


def main() -> None:
    """Run CSV validation from the command line."""
    import argparse

    parser = argparse.ArgumentParser(description="Validate a ready-to-send CSV")
    parser.add_argument("path", type=Path)
    arguments = parser.parse_args()
    summary = import_ready_to_send(arguments.path)
    print(f"Queued {summary.queued}, skipped {summary.skipped}")


if __name__ == "__main__":
    main()
