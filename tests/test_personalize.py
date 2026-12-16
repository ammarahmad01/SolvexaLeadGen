import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from solvexa_leadgen.clients import build_personalization_client
from solvexa_leadgen.config import Settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.personalize import (
    CALL_TO_ACTIONS,
    OFFER_SENTENCES,
    DraftValidationError,
    EmailDraft,
    MockClaudeClient,
    PersonalizationContext,
    personalize_leads,
    validate_draft,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _context() -> PersonalizationContext:
    return PersonalizationContext(
        domain="cedarhouserealty.com",
        company="Cedar House Realty",
        first_name="Maya",
        last_name="Bennett",
        city="Austin",
        state="TX",
        score=4,
        audit_sentences=[
            "I noticed Cedar House Realty's mobile PageSpeed score was 38/100.",
            "I noticed no chat widget was detected on Cedar House Realty's homepage.",
        ],
    )


def _valid_draft() -> EmailDraft:
    return MockClaudeClient(FIXTURES / "personalization.json").generate(_context())


def test_mock_claude_fixture_draft_passes_strict_validation() -> None:
    context = _context()
    draft = _valid_draft()

    assert validate_draft(draft, context) == draft
    assert draft.subject == "Quick question for Cedar House Realty"


def test_personalization_client_selection_uses_mock_mode_and_configured_model() -> None:
    mock_client = build_personalization_client(
        Settings(_env_file=None, mock_apis=True),
        FIXTURES / "personalization.json",
    )
    live_client = build_personalization_client(
        Settings(
            _env_file=None,
            mock_apis=False,
            anthropic_api_key="test-key",
            anthropic_model="model-from-settings",
        )
    )

    assert isinstance(mock_client, MockClaudeClient)
    assert live_client.model == "model-from-settings"


@pytest.mark.parametrize(
    ("field", "replacement", "message"),
    [
        (
            "body",
            "Hi Maya,\n\nI noticed a competitor doubled your leads.\n\n"
            "Solvexa builds AI lead-response and follow-up tools "
            "for real estate teams.\n\n"
            "Would a short overview be useful?",
            "audit sentence",
        ),
        (
            "body",
            "Hi Maya,\n\nI noticed Cedar House Realty's mobile PageSpeed score "
            "was 38/100.\n\n"
            "We guarantee great results.\n\nWould a short overview be useful?",
            "banned",
        ),
        ("followup_1", "Would a short overview be useful — now?", "Em dashes"),
        ("followup_2", "Hi [Name], are you interested?", "placeholder"),
    ],
)
def test_draft_validation_rejects_unsupported_or_disallowed_copy(
    field: str,
    replacement: str,
    message: str,
) -> None:
    draft = _valid_draft().model_copy(update={field: replacement})

    with pytest.raises(DraftValidationError, match=message):
        validate_draft(draft, _context())


def test_draft_validation_rejects_missing_followup_fields() -> None:
    with pytest.raises(ValidationError):
        EmailDraft.model_validate(
            {
                "subject": "Question for Cedar House Realty",
                "body": "Hi Maya,",
                "followup_1": "Follow-up",
            }
        )


def test_draft_validation_enforces_strict_under_90_word_limit() -> None:
    company = " ".join(["Realty"] * 100)
    evidence = f"I noticed {company}'s website appears to use WordPress."
    context = _context().model_copy(
        update={"company": company, "audit_sentences": [evidence]}
    )
    draft = EmailDraft(
        subject=f"Quick question for {company}",
        body=(
            f"Hi {context.first_name},\n\n{evidence}\n\n"
            f"{OFFER_SENTENCES[0]}\n\n{CALL_TO_ACTIONS[0]}"
        ),
        followup_1="Would it be useful if I sent a short overview?",
        followup_2="Is improving the inquiry experience a priority for your team?",
        followup_3="Should I close the loop, or would a brief conversation help?",
    )

    with pytest.raises(DraftValidationError, match="under 90"):
        validate_draft(draft, context)


def test_personalize_runner_saves_valid_draft_and_keeps_review_pending(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "personalize.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        cursor = connection.execute(
            """
            INSERT INTO leads
                (company, domain, first_name, last_name, city, state, email,
                 email_status, score, triggers)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'valid', 4, ?)
            """,
            (
                "Cedar House Realty",
                "cedarhouserealty.com",
                "Maya",
                "Bennett",
                "Austin",
                "TX",
                "maya@cedarhouserealty.com",
                json.dumps(["slow_mobile"]),
            ),
        )
        lead_id = cursor.lastrowid
        connection.execute(
            """
            INSERT INTO audit_findings
                (lead_id, check_name, observed, value)
            VALUES (?, 'slow_mobile', 1, '38')
            """,
            (lead_id,),
        )
        connection.commit()
    finally:
        connection.close()

    personalized = personalize_leads(
        MockClaudeClient(FIXTURES / "personalization.json"),
        database_path,
    )

    assert personalized == 1
    connection = get_connection(database_path)
    try:
        row = connection.execute(
            """
            SELECT email_subject, email_body, followup_1, followup_2, followup_3,
                   personalized_at, review_status
            FROM leads WHERE id = ?
            """,
            (lead_id,),
        ).fetchone()
    finally:
        connection.close()
    assert row["email_subject"] == "Quick question for Cedar House Realty"
    assert "38/100" in row["email_body"]
    assert row["followup_3"]
    assert row["personalized_at"]
    assert row["review_status"] == "pending"


def test_invalid_draft_retries_twice_then_marks_manual_review(tmp_path: Path) -> None:
    database_path = tmp_path / "manual-review.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        cursor = connection.execute(
            """
            INSERT INTO leads
                (company, domain, first_name, email, email_status, score)
            VALUES ('Cedar House Realty', 'cedarhouserealty.com', 'Maya',
                    'maya@cedarhouserealty.com', 'valid', 3)
            """
        )
        lead_id = cursor.lastrowid
        connection.execute(
            """
            INSERT INTO audit_findings
                (lead_id, check_name, observed, value)
            VALUES (?, 'no_chat', 1, '')
            """,
            (lead_id,),
        )
        connection.commit()
    finally:
        connection.close()

    class AlwaysInvalidClient:
        calls = 0

        def generate(
            self, context: PersonalizationContext, feedback: str = ""
        ) -> EmailDraft:
            self.calls += 1
            return _valid_draft().model_copy(
                update={
                    "body": "Hi Maya,\n\nThis website will lose you leads.\n\n"
                    "Solvexa builds AI lead-response and follow-up tools "
                    "for real estate teams.\n\n"
                    "Would a short overview be useful?"
                }
            )

    client = AlwaysInvalidClient()
    assert personalize_leads(client, database_path) == 0
    assert client.calls == 3

    connection = get_connection(database_path)
    try:
        row = connection.execute(
            "SELECT review_status, email_subject FROM leads WHERE id = ?",
            (lead_id,),
        ).fetchone()
    finally:
        connection.close()
    assert row["review_status"] == "needs_manual_review"
    assert row["email_subject"] == ""


def test_personalization_requires_audit_evidence(tmp_path: Path) -> None:
    database_path = tmp_path / "no-evidence.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        connection.execute(
            """
            INSERT INTO leads
                (company, domain, first_name, email, email_status, score)
            VALUES ('Cedar House Realty', 'cedarhouserealty.com', 'Maya',
                    'maya@cedarhouserealty.com', 'valid', 3)
            """
        )
        connection.commit()
    finally:
        connection.close()

    assert (
        personalize_leads(
            MockClaudeClient(FIXTURES / "personalization.json"),
            database_path,
        )
        == 0
    )
