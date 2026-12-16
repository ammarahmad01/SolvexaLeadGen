"""Lead qualification scoring."""

import json
from datetime import UTC, datetime
from pathlib import Path

from solvexa_leadgen.db import get_connection, initialize_database


def compute_score(
    triggers: list[str],
    title: str,
    recent_activity: bool,
) -> int:
    """Score one lead using one point per trigger and the defined bonuses."""
    score = len(set(triggers))
    if title.strip().casefold() in {"broker", "owner"}:
        score += 1
    if recent_activity:
        score += 1
    return score


def score_leads(database_path: Path | str | None = None) -> int:
    """Score all leads and persist scores and pipeline events."""
    initialize_database(database_path)
    connection = get_connection(database_path)
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        leads = connection.execute(
            "SELECT id, triggers, title, recent_activity FROM leads ORDER BY id"
        ).fetchall()
        for lead in leads:
            triggers = json.loads(lead["triggers"] or "[]")
            if not isinstance(triggers, list) or not all(
                isinstance(trigger, str) for trigger in triggers
            ):
                raise ValueError(f"Invalid trigger data for lead {lead['id']}")
            score = compute_score(
                triggers,
                lead["title"],
                bool(lead["recent_activity"]),
            )
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET score = ?, scored_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (score, timestamp, timestamp, lead["id"]),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'scoring', ?, ?)
                    """,
                    (lead["id"], "scored", str(score)),
                )
        return len(leads)
    finally:
        connection.close()
