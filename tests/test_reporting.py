import base64
from pathlib import Path

from fastapi.testclient import TestClient

from solvexa_leadgen.config import Settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.reporting import get_report_stats
from solvexa_leadgen.review.app import create_review_app


def _insert_lead(
    connection,
    email: str,
    send_status: str,
    email_status: str = "valid",
    review_status: str = "approved",
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO leads
            (company, domain, email, email_status, review_status, send_status)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            "Example Realty",
            f"{email.partition('@')[0]}.example",
            email,
            email_status,
            review_status,
            send_status,
        ),
    )
    return int(cursor.lastrowid)


def test_report_counts_and_rates_use_contacted_leads(tmp_path: Path) -> None:
    database_path = tmp_path / "report.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        active = _insert_lead(connection, "active@example.com", "active")
        replied = _insert_lead(connection, "replied@example.com", "replied")
        bounced = _insert_lead(connection, "bounced@example.com", "bounced")
        opted_out = _insert_lead(connection, "optout@example.com", "unsubscribed")
        _insert_lead(
            connection,
            "pending@example.com",
            "queued",
            email_status="risky",
            review_status="pending",
        )
        for index, lead_id in enumerate((active, active, replied, bounced, opted_out)):
            connection.execute(
                """
                INSERT INTO sends (lead_id, step, gmail_message_id)
                VALUES (?, ?, ?)
                """,
                (lead_id, (index % 4) + 1, f"message-{index}"),
            )
        connection.commit()
    finally:
        connection.close()

    report = get_report_stats(database_path)

    assert report.leads_found == 5
    assert report.verified == 4
    assert report.approved == 4
    assert report.contacted == 4
    assert report.emails_sent == 5
    assert report.replied == 1
    assert report.bounced == 1
    assert report.opted_out == 1
    assert report.reply_rate == 0.25
    assert report.bounce_rate == 0.25
    assert report.opt_out_rate == 0.25


def test_dashboard_is_authenticated_and_displays_metrics(tmp_path: Path) -> None:
    database_path = tmp_path / "dashboard.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        _insert_lead(connection, "approved@example.com", "queued")
        connection.commit()
    finally:
        connection.close()
    app = create_review_app(
        database_path,
        Settings(_env_file=None, review_password="dashboard-secret"),
    )
    client = TestClient(app)
    token = base64.b64encode(b"reviewer:dashboard-secret").decode()

    assert client.get("/dashboard").status_code == 401
    response = client.get(
        "/dashboard",
        headers={"Authorization": f"Basic {token}"},
    )

    assert response.status_code == 200
    assert "Outreach dashboard" in response.text
    assert "Leads found" in response.text
    assert "Approved" in response.text
    assert "0.0%" in response.text
