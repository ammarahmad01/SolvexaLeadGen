from pathlib import Path

from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.score import compute_score, score_leads


def test_compute_score_counts_unique_triggers_and_exact_title_bonus() -> None:
    assert compute_score(["no_chat", "no_chat", "slow_mobile"], "Owner", True) == 4
    assert compute_score(["no_chat"], "Managing Broker", False) == 1
    assert compute_score([], "Broker", False) == 1
    assert compute_score([], "Founder", True) == 1


def test_score_runner_persists_trigger_title_and_activity_points(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "score.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        connection.execute(
            """
            INSERT INTO leads (company, title, recent_activity, triggers)
            VALUES (?, ?, ?, ?)
            """,
            ("Example Realty", "Owner", 1, '["no_chat", "slow_mobile"]'),
        )
        connection.commit()
    finally:
        connection.close()

    assert score_leads(database_path) == 1

    connection = get_connection(database_path)
    try:
        row = connection.execute("SELECT score, scored_at FROM leads").fetchone()
    finally:
        connection.close()
    assert row["score"] == 4
    assert row["scored_at"]
