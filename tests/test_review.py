import base64
import re
from pathlib import Path

from fastapi.testclient import TestClient

from solvexa_leadgen.config import Settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.review.app import create_review_app


def _insert_review_lead(
    database_path: Path,
    company: str,
    domain: str,
    first_name: str,
    email: str,
    score: int,
) -> int:
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        cursor = connection.execute(
            """
            INSERT INTO leads
                (company, domain, first_name, email, email_status, score,
                 email_subject, email_body, followup_1, followup_2, followup_3,
                 personalized_at)
            VALUES (?, ?, ?, ?, 'valid', ?,
                    ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (
                company,
                domain,
                first_name,
                email,
                score,
                f"Quick question for {company}",
                f"Hi {first_name},\n\n"
                f"I noticed no chat widget was detected on {company}'s homepage."
                "\n\nSolvexa builds AI lead-response and follow-up tools "
                "for real estate teams."
                "\n\nWould a short overview be useful?",
                "Would it be useful if I sent a short overview?",
                "Is improving the inquiry experience a priority for your team?",
                "Should I close the loop, or would a brief conversation help?",
            ),
        )
        lead_id = int(cursor.lastrowid)
        connection.execute(
            """
            INSERT INTO audit_findings
                (lead_id, check_name, observed, value)
            VALUES (?, 'no_chat', 1, '')
            """,
            (lead_id,),
        )
        connection.commit()
        return lead_id
    finally:
        connection.close()


def _csrf(client: TestClient) -> str:
    response = client.get("/review")
    assert response.status_code == 200
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match
    return match.group(1)


def _client(database_path: Path, password: str = "review-secret") -> TestClient:
    settings = Settings(_env_file=None, review_password=password)
    app = create_review_app(database_path, settings)
    client = TestClient(app)
    token = base64.b64encode(f"reviewer:{password}".encode()).decode()
    client.headers["Authorization"] = f"Basic {token}"
    return client


def test_review_page_requires_password_and_shows_audit_findings(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "review.db"
    _insert_review_lead(
        database_path,
        "Cedar House Realty",
        "cedarhouserealty.com",
        "Maya",
        "maya@cedarhouserealty.com",
        3,
    )
    app = create_review_app(
        database_path,
        Settings(_env_file=None, review_password="review-secret"),
    )

    assert TestClient(app).get("/review").status_code == 401
    response = _client(database_path).get("/review")

    assert response.status_code == 200
    assert "Cedar House Realty" in response.text
    assert "no chat" in response.text
    assert "no chat widget was detected" in response.text


def test_review_fails_closed_when_password_is_not_configured(
    tmp_path: Path,
) -> None:
    app = create_review_app(
        tmp_path / "closed.db",
        Settings(_env_file=None, review_password=None),
    )

    response = TestClient(app).get("/review")

    assert response.status_code == 503


def test_review_rejects_wrong_password(tmp_path: Path) -> None:
    app = create_review_app(
        tmp_path / "wrong-password.db",
        Settings(_env_file=None, review_password="right-password"),
    )
    client = TestClient(app)
    token = base64.b64encode(b"reviewer:wrong-password").decode()

    response = client.get(
        "/review",
        headers={"Authorization": f"Basic {token}"},
    )

    assert response.status_code == 401


def test_edit_and_approve_reject_unsupported_copy(tmp_path: Path) -> None:
    database_path = tmp_path / "actions.db"
    lead_id = _insert_review_lead(
        database_path,
        "Cedar House Realty",
        "cedarhouserealty.com",
        "Maya",
        "maya@cedarhouserealty.com",
        3,
    )
    client = _client(database_path)
    csrf_token = _csrf(client)

    edit_response = client.post(
        f"/review/{lead_id}/edit",
        data={
            "csrf_token": csrf_token,
            "subject": "Quick question for Cedar House Realty",
            "body": "Hi Maya,\n\nI noticed you doubled your leads.\n\n"
            "Solvexa builds AI lead-response and follow-up tools "
            "for real estate teams.\n\n"
            "Would a short overview be useful?",
            "followup_1": "Would it be useful if I sent a short overview?",
            "followup_2": "Is improving the inquiry experience a priority "
            "for your team?",
            "followup_3": "Should I close the loop, or would a brief "
            "conversation help?",
        },
        follow_redirects=False,
    )
    assert edit_response.status_code == 400

    approve_response = client.post(
        f"/review/{lead_id}/approve",
        data={"csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert approve_response.status_code == 303

    connection = get_connection(database_path)
    try:
        assert (
            connection.execute(
                "SELECT review_status FROM leads WHERE id = ?", (lead_id,)
            ).fetchone()["review_status"]
            == "approved"
        )
    finally:
        connection.close()


def test_edit_saves_validated_copy_and_reject_marks_status(tmp_path: Path) -> None:
    database_path = tmp_path / "edit-reject.db"
    first_id = _insert_review_lead(
        database_path,
        "Cedar House Realty",
        "cedarhouserealty.com",
        "Maya",
        "maya@cedarhouserealty.com",
        3,
    )
    second_id = _insert_review_lead(
        database_path,
        "Pine Peak Realty",
        "pinepeak.example",
        "Evan",
        "evan@pinepeak.example",
        2,
    )
    client = _client(database_path)
    csrf_token = _csrf(client)
    edit_response = client.post(
        f"/review/{first_id}/edit",
        data={
            "csrf_token": csrf_token,
            "subject": "A quick question for Cedar House Realty",
            "body": "Hi Maya,\n\nI noticed no chat widget was detected on "
            "Cedar House Realty's homepage.\n\n"
            "Solvexa builds AI lead-response and follow-up tools "
            "for real estate teams.\n\n"
            "Would you be open to a brief conversation?",
            "followup_1": "Should I send a brief overview?",
            "followup_2": "Is this something your team is looking at right now?",
            "followup_3": "Would a brief conversation be useful, or should "
            "I close the loop?",
        },
        follow_redirects=False,
    )
    reject_response = client.post(
        f"/review/{second_id}/reject",
        data={"csrf_token": csrf_token},
        follow_redirects=False,
    )

    assert edit_response.status_code == 303
    assert reject_response.status_code == 303
    connection = get_connection(database_path)
    try:
        rows = connection.execute(
            "SELECT id, review_status, email_subject FROM leads ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    assert rows[0]["review_status"] == "pending"
    assert rows[0]["email_subject"] == "A quick question for Cedar House Realty"
    assert rows[1]["review_status"] == "rejected"


def test_bulk_approval_only_approves_valid_qualified_score_three_plus(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "bulk.db"
    high_score_id = _insert_review_lead(
        database_path,
        "Cedar House Realty",
        "cedarhouserealty.com",
        "Maya",
        "maya@cedarhouserealty.com",
        3,
    )
    low_score_id = _insert_review_lead(
        database_path,
        "Pine Peak Realty",
        "pinepeak.example",
        "Evan",
        "evan@pinepeak.example",
        2,
    )
    client = _client(database_path)

    response = client.post(
        "/review/bulk-approve",
        data={"csrf_token": _csrf(client)},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Bulk approved 1 draft(s)." in response.text
    connection = get_connection(database_path)
    try:
        statuses = dict(
            connection.execute("SELECT id, review_status FROM leads").fetchall()
        )
    finally:
        connection.close()
    assert statuses[high_score_id] == "approved"
    assert statuses[low_score_id] == "pending"


def test_review_mutations_require_csrf_token(tmp_path: Path) -> None:
    database_path = tmp_path / "csrf.db"
    lead_id = _insert_review_lead(
        database_path,
        "Cedar House Realty",
        "cedarhouserealty.com",
        "Maya",
        "maya@cedarhouserealty.com",
        3,
    )
    response = _client(database_path).post(f"/review/{lead_id}/reject", data={})

    assert response.status_code == 403
