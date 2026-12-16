"""Audit-grounded email personalization and deterministic output validation."""

import json
import re
import sqlite3
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from solvexa_leadgen.db import get_connection, initialize_database

OFFER_SENTENCES = (
    "Solvexa builds AI lead-response and follow-up tools for real estate teams.",
)
CALL_TO_ACTIONS = (
    "Would a short overview be useful?",
    "Would you be open to a brief conversation?",
    "Is this worth a quick conversation?",
)
FOLLOWUP_OPTIONS = (
    (
        "Would it be useful if I sent a short overview?",
        "Should I send a brief overview?",
    ),
    (
        "Is improving the inquiry experience a priority for your team?",
        "Is this something your team is looking at right now?",
    ),
    (
        "Should I close the loop, or would a brief conversation help?",
        "Would a brief conversation be useful, or should I close the loop?",
    ),
)
BANNED_PATTERN = re.compile(
    r"\bguarantee\b|\b100\s*(?:percent|%)|\bact\s+now\b", re.IGNORECASE
)
PLACEHOLDER_PATTERN = re.compile(r"\[[^\]]+\]|\{[^}]+\}")


class DraftValidationError(ValueError):
    """A generated draft failed a required safety or formatting check."""


class EmailDraft(BaseModel):
    """The subject and four plain-text messages in one outreach sequence."""

    model_config = ConfigDict(extra="forbid")

    subject: str
    body: str
    followup_1: str
    followup_2: str
    followup_3: str


class PersonalizationContext(BaseModel):
    """Only lead identity and observed audit facts supplied to the model."""

    domain: str
    company: str
    first_name: str
    last_name: str
    city: str
    state: str
    score: int
    audit_sentences: list[str]


class PersonalizationClient(Protocol):
    """Interface implemented by real and fixture-backed personalization clients."""

    def generate(
        self,
        context: PersonalizationContext,
        feedback: str = "",
    ) -> EmailDraft:
        """Draft a sequence using the supplied audit evidence only."""


class ClaudePersonalizationClient:
    """Use Anthropic Messages API with the model selected by configuration."""

    def __init__(self, api_key: str, model: str) -> None:
        if not model.strip():
            raise ValueError("ANTHROPIC_MODEL must be configured")
        from anthropic import Anthropic

        self.client = Anthropic(api_key=api_key)
        self.model = model

    def generate(
        self,
        context: PersonalizationContext,
        feedback: str = "",
    ) -> EmailDraft:
        system_prompt = (
            "Write concise, plain-text cold emails for Solvexa. Return only a JSON "
            "object with exactly subject, body, followup_1, followup_2, and "
            "followup_3. Use exactly one supplied audit sentence verbatim in body, "
            "say 'I noticed' in that sentence, and add no other company-specific "
            "claims. Use only one approved offer sentence and one approved "
            "question from the instructions. Use the approved subject and "
            "follow-up options exactly. Initial body must be under 90 words. "
            "Use the correct first name and company. No placeholders, banned "
            "claims, or em dashes."
        )
        prompt = {
            "company": context.company,
            "first_name": context.first_name,
            "city": context.city,
            "state": context.state,
            "audit_sentences": context.audit_sentences,
            "approved_subjects": [
                f"Quick question for {context.company}",
                f"A quick question for {context.company}",
                f"Question for {context.company}",
                f"Quick question about {context.company}'s website",
            ],
            "approved_offer_sentences": OFFER_SENTENCES,
            "approved_questions": CALL_TO_ACTIONS,
            "approved_followups": FOLLOWUP_OPTIONS,
            "required_body_format": [
                f"Hi {context.first_name},",
                "one exact audit sentence",
                "one approved offer sentence",
                "one approved question",
            ],
            "correction_from_previous_attempt": feedback,
        }
        response = self.client.messages.create(
            model=self.model,
            max_tokens=700,
            system=system_prompt,
            messages=[
                {
                    "role": "user",
                    "content": json.dumps(prompt, ensure_ascii=True),
                }
            ],
        )
        text = "".join(
            block.text
            for block in response.content
            if getattr(block, "type", "") == "text"
        )
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise DraftValidationError("Claude response was not valid JSON") from error
        if not isinstance(data, dict):
            raise DraftValidationError("Claude response must be a JSON object")
        try:
            return EmailDraft.model_validate(data)
        except ValidationError as error:
            raise DraftValidationError(
                "Claude response did not match the draft schema"
            ) from error


class MockClaudeClient:
    """Fill deterministic email templates from the personalization fixture."""

    def __init__(self, fixture_path: Path) -> None:
        with fixture_path.open(encoding="utf-8") as file:
            self.templates: dict[str, dict[str, str]] = json.load(file)

    def generate(
        self,
        context: PersonalizationContext,
        feedback: str = "",
    ) -> EmailDraft:
        template = self.templates.get(context.domain)
        if template is None:
            raise KeyError(f"No personalization fixture for {context.domain}")
        values = {
            "company": context.company,
            "first_name": context.first_name,
            "audit_sentence": context.audit_sentences[0],
        }
        return EmailDraft.model_validate(
            {key: value.format_map(values) for key, value in template.items()}
        )


def build_audit_sentences(
    company: str,
    findings: list[dict[str, object]],
) -> list[str]:
    """Translate observed audit records into cautious, evidence-backed sentences."""
    sentences: list[str] = []
    for finding in findings:
        if not finding["observed"]:
            continue
        key = str(finding["check_name"])
        value = str(finding["value"] or "")
        if key == "slow_mobile" and value.isdigit() and 0 <= int(value) <= 100:
            sentences.append(
                f"I noticed {company}'s mobile PageSpeed score was {value}/100."
            )
        elif key == "no_https":
            sentences.append(
                f"I noticed {company}'s homepage loaded without HTTPS when checked."
            )
        elif key == "no_mobile_viewport":
            sentences.append(
                f"I noticed a mobile viewport setting was not detected on "
                f"{company}'s homepage."
            )
        elif key == "no_chat":
            sentences.append(
                f"I noticed no chat widget was detected on {company}'s homepage."
            )
        elif key == "no_booking":
            sentences.append(
                f"I noticed no online booking tool was detected on "
                f"{company}'s homepage."
            )
        elif key == "outdated_copyright" and value.isdigit():
            sentences.append(
                f"I noticed the website for {company} showed a {value} copyright year."
            )
        elif key == "no_crm_tracking":
            sentences.append(
                f"I noticed no CRM or tracking script was detected on "
                f"{company}'s homepage."
            )
        elif key == "contact_form_only":
            sentences.append(
                f"I noticed {company}'s homepage had a contact form, but no chat "
                "or booking tool was detected."
            )
        elif key == "cms" and value:
            sentences.append(f"I noticed {company}'s website appears to use {value}.")
    return list(dict.fromkeys(sentences))


def validate_draft(
    draft: EmailDraft,
    context: PersonalizationContext,
) -> EmailDraft:
    """Reject unsupported claims, placeholders, policy violations, and bad copy."""
    fields = (
        draft.subject,
        draft.body,
        draft.followup_1,
        draft.followup_2,
        draft.followup_3,
    )
    if any(not field.strip() for field in fields):
        raise DraftValidationError("All five email fields must contain text")
    if any("\u2014" in field for field in fields):
        raise DraftValidationError("Em dashes are not allowed")
    if any(BANNED_PATTERN.search(field) for field in fields):
        raise DraftValidationError("Draft contains a banned claim or phrase")
    if any(PLACEHOLDER_PATTERN.search(field) for field in fields):
        raise DraftValidationError("Draft contains leftover placeholder text")

    approved_subjects = {
        f"Quick question for {context.company}".casefold(),
        f"A quick question for {context.company}".casefold(),
        f"Question for {context.company}".casefold(),
        f"Quick question about {context.company}'s website".casefold(),
    }
    if draft.subject.strip().casefold() not in approved_subjects:
        raise DraftValidationError(
            "Subject must use an approved, company-specific neutral format"
        )

    paragraphs = [
        re.sub(r"\s+", " ", paragraph).strip()
        for paragraph in re.split(r"\n\s*\n", draft.body.strip())
        if paragraph.strip()
    ]
    if len(paragraphs) != 4:
        raise DraftValidationError(
            "Body must contain greeting, fact, offer, and question"
        )
    if paragraphs[0].casefold() != f"hi {context.first_name},".casefold():
        raise DraftValidationError("Body must greet the correct first name")
    if not context.audit_sentences or paragraphs[1].casefold() not in {
        sentence.casefold() for sentence in context.audit_sentences
    }:
        raise DraftValidationError(
            "Body must use exactly one provided audit sentence verbatim"
        )
    if paragraphs[2].casefold() not in {
        sentence.casefold() for sentence in OFFER_SENTENCES
    }:
        raise DraftValidationError("Body contains an unapproved offer or claim")
    if paragraphs[3].casefold() not in {
        question.casefold() for question in CALL_TO_ACTIONS
    }:
        raise DraftValidationError("Body must end with an approved simple question")
    if len(re.findall(r"\b[\w']+\b", draft.body)) >= 90:
        raise DraftValidationError("Initial email body must be under 90 words")
    for index, followup in enumerate(
        (draft.followup_1, draft.followup_2, draft.followup_3)
    ):
        if followup.strip().casefold() not in {
            option.casefold() for option in FOLLOWUP_OPTIONS[index]
        }:
            raise DraftValidationError(
                f"Follow-up {index + 1} contains unapproved factual copy"
            )
    if context.first_name.casefold() not in draft.body.casefold():
        raise DraftValidationError("First name is missing from the initial email")
    if (
        context.company.casefold()
        not in draft.subject.casefold() + draft.body.casefold()
    ):
        raise DraftValidationError("Company is missing from the initial email")
    return draft


def _mark_manual_review(
    connection: sqlite3.Connection,
    lead_id: int,
    timestamp: str,
    reason: str,
) -> None:
    with connection:
        connection.execute(
            """
            UPDATE leads SET review_status = 'needs_manual_review',
                updated_at = ? WHERE id = ?
            """,
            (timestamp, lead_id),
        )
        connection.execute(
            """
            INSERT INTO pipeline_events (lead_id, stage, outcome, details)
            VALUES (?, 'personalization', 'needs_manual_review', ?)
            """,
            (lead_id, reason[:500]),
        )


def personalize_leads(
    client: PersonalizationClient,
    database_path: Path | str | None = None,
    limit: int | None = None,
) -> int:
    """Validate eligible drafts and route persistent failures to human review."""
    from datetime import UTC, datetime

    initialize_database(database_path)
    connection = get_connection(database_path)
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    personalized = 0
    try:
        query = """
            SELECT id, domain, company, first_name, last_name, city, state, score
            FROM leads
            WHERE email_status = 'valid' AND score >= 2
              AND domain IS NOT NULL AND domain <> ''
              AND review_status = 'pending' AND personalized_at IS NULL
            ORDER BY score DESC, id
        """
        leads = connection.execute(query).fetchall()
        if limit is not None:
            leads = leads[: max(0, limit)]
        for lead in leads:
            finding_rows = connection.execute(
                """
                SELECT check_name, observed, value
                FROM audit_findings WHERE lead_id = ? ORDER BY id
                """,
                (lead["id"],),
            ).fetchall()
            facts = build_audit_sentences(
                lead["company"],
                [dict(finding) for finding in finding_rows],
            )
            if not lead["first_name"] or not lead["company"] or not facts:
                _mark_manual_review(
                    connection,
                    lead["id"],
                    timestamp,
                    "Missing name, company, or observed audit evidence",
                )
                continue
            context = PersonalizationContext(
                domain=lead["domain"] or "",
                company=lead["company"],
                first_name=lead["first_name"],
                last_name=lead["last_name"],
                city=lead["city"],
                state=lead["state"],
                score=lead["score"],
                audit_sentences=facts,
            )
            feedback = ""
            draft: EmailDraft | None = None
            attempts = 0
            for _attempt in range(3):
                attempts += 1
                try:
                    candidate = client.generate(context, feedback)
                    draft = validate_draft(candidate, context)
                    break
                except (DraftValidationError, ValidationError) as error:
                    feedback = f"Validation failed: {error}"
            if draft is None:
                _mark_manual_review(
                    connection,
                    lead["id"],
                    timestamp,
                    feedback or "Draft did not pass validation",
                )
                continue
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET email_subject = ?, email_body = ?,
                        followup_1 = ?, followup_2 = ?, followup_3 = ?,
                        personalized_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        draft.subject,
                        draft.body,
                        draft.followup_1,
                        draft.followup_2,
                        draft.followup_3,
                        timestamp,
                        timestamp,
                        lead["id"],
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'personalization', 'drafted', ?)
                    """,
                    (lead["id"], f"Validated in {attempts} attempt(s)"),
                )
            personalized += 1
        return personalized
    finally:
        connection.close()
