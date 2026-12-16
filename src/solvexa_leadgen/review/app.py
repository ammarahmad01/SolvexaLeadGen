"""Password-protected FastAPI review queue for generated outreach drafts."""

import hashlib
import hmac
import sqlite3
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from jinja2 import select_autoescape
from pydantic import ValidationError
from starlette.templating import Jinja2Templates

from solvexa_leadgen.config import Settings, get_settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.personalize import (
    DraftValidationError,
    EmailDraft,
    PersonalizationContext,
    build_audit_sentences,
    validate_draft,
)
from solvexa_leadgen.reporting import get_report_stats


def _csrf_token(password: str) -> str:
    return hmac.new(
        password.encode("utf-8"),
        b"solvexa-leadgen-review-csrf-v1",
        hashlib.sha256,
    ).hexdigest()


async def _form_data(request: Request) -> dict[str, str]:
    try:
        parsed = parse_qs(
            (await request.body()).decode("utf-8"),
            keep_blank_values=True,
            max_num_fields=20,
        )
    except (UnicodeDecodeError, ValueError) as error:
        raise HTTPException(
            status_code=400, detail="Invalid form submission"
        ) from error
    return {key: values[-1] for key, values in parsed.items() if values}


def _require_csrf(form: dict[str, str], password: str) -> None:
    supplied = form.get("csrf_token", "")
    if not hmac.compare_digest(supplied, _csrf_token(password)):
        raise HTTPException(status_code=403, detail="Invalid form token")


def _require_pending_lead(
    connection: sqlite3.Connection,
    lead_id: int,
) -> sqlite3.Row:
    lead = connection.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if lead["review_status"] != "pending":
        raise HTTPException(status_code=409, detail="Lead is not pending review")
    return lead


def _draft_context(
    connection: sqlite3.Connection,
    lead: sqlite3.Row,
) -> tuple[EmailDraft, PersonalizationContext]:
    findings = connection.execute(
        """
        SELECT check_name, observed, value
        FROM audit_findings WHERE lead_id = ? ORDER BY id
        """,
        (lead["id"],),
    ).fetchall()
    sentences = build_audit_sentences(
        lead["company"],
        [dict(finding) for finding in findings],
    )
    context = PersonalizationContext(
        domain=lead["domain"] or "",
        company=lead["company"],
        first_name=lead["first_name"],
        last_name=lead["last_name"],
        city=lead["city"],
        state=lead["state"],
        score=lead["score"],
        audit_sentences=sentences,
    )
    draft = EmailDraft(
        subject=lead["email_subject"],
        body=lead["email_body"],
        followup_1=lead["followup_1"],
        followup_2=lead["followup_2"],
        followup_3=lead["followup_3"],
    )
    return draft, context


def create_review_app(
    database_path: Path | str | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """Create the password-protected draft review application."""
    app_settings = settings or get_settings()
    resolved_database = database_path or app_settings.database_path
    initialize_database(resolved_database)
    template_directory = Path(__file__).parent / "templates"
    templates = Jinja2Templates(directory=str(template_directory))
    templates.env.autoescape = select_autoescape(("html", "xml"))
    security = HTTPBasic(auto_error=False)
    app = FastAPI(title="Solvexa Lead Review")

    def authenticate(
        credentials: Annotated[
            HTTPBasicCredentials | None,
            Depends(security),
        ],
    ) -> None:
        password = (
            app_settings.review_password.get_secret_value()
            if app_settings.review_password
            else ""
        )
        if not password:
            raise HTTPException(
                status_code=503,
                detail="Review password is not configured",
            )
        if credentials is None or not (
            hmac.compare_digest(credentials.username, "reviewer")
            and hmac.compare_digest(credentials.password, password)
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid review credentials",
                headers={"WWW-Authenticate": "Basic"},
            )

    @app.get(
        "/review",
        response_class=HTMLResponse,
        dependencies=[Depends(authenticate)],
    )
    def review_queue(request: Request, bulk_approved: int = 0) -> HTMLResponse:
        connection = get_connection(resolved_database)
        try:
            leads = connection.execute(
                """
                SELECT * FROM leads
                WHERE review_status = 'pending'
                ORDER BY score DESC, id
                """
            ).fetchall()
            cards = []
            for lead in leads:
                findings = connection.execute(
                    """
                    SELECT check_name, observed, value, details
                    FROM audit_findings WHERE lead_id = ? ORDER BY id
                    """,
                    (lead["id"],),
                ).fetchall()
                cards.append(
                    {"lead": dict(lead), "findings": [dict(row) for row in findings]}
                )
        finally:
            connection.close()
        password = app_settings.review_password.get_secret_value()
        return templates.TemplateResponse(
            request=request,
            name="review.html",
            context={
                "cards": cards,
                "csrf_token": _csrf_token(password),
                "bulk_approved": bulk_approved,
            },
        )

    @app.get(
        "/dashboard",
        response_class=HTMLResponse,
        dependencies=[Depends(authenticate)],
    )
    def dashboard(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={"stats": get_report_stats(resolved_database)},
        )

    @app.post(
        "/review/{lead_id}/approve",
        dependencies=[Depends(authenticate)],
    )
    async def approve(lead_id: int, request: Request) -> RedirectResponse:
        form = await _form_data(request)
        password = app_settings.review_password.get_secret_value()
        _require_csrf(form, password)
        connection = get_connection(resolved_database)
        try:
            lead = _require_pending_lead(connection, lead_id)
            if lead["email_status"] != "valid" or lead["score"] < 2:
                raise HTTPException(
                    status_code=409,
                    detail="Lead must have a valid email and score of at least 2",
                )
            try:
                draft, context = _draft_context(connection, lead)
                validate_draft(draft, context)
            except (DraftValidationError, ValidationError) as error:
                raise HTTPException(
                    status_code=409,
                    detail=f"Draft did not pass validation: {error}",
                ) from error
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET review_status = 'approved',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (lead_id,),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'review', 'approved', 'Individual approval')
                    """,
                    (lead_id,),
                )
        finally:
            connection.close()
        return RedirectResponse("/review", status_code=303)

    @app.post(
        "/review/{lead_id}/reject",
        dependencies=[Depends(authenticate)],
    )
    async def reject(lead_id: int, request: Request) -> RedirectResponse:
        form = await _form_data(request)
        _require_csrf(form, app_settings.review_password.get_secret_value())
        connection = get_connection(resolved_database)
        try:
            _require_pending_lead(connection, lead_id)
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET review_status = 'rejected',
                        updated_at = CURRENT_TIMESTAMP WHERE id = ?
                    """,
                    (lead_id,),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'review', 'rejected', 'Individual rejection')
                    """,
                    (lead_id,),
                )
        finally:
            connection.close()
        return RedirectResponse("/review", status_code=303)

    @app.post(
        "/review/{lead_id}/edit",
        dependencies=[Depends(authenticate)],
    )
    async def edit(lead_id: int, request: Request) -> RedirectResponse:
        form = await _form_data(request)
        _require_csrf(form, app_settings.review_password.get_secret_value())
        try:
            draft = EmailDraft(
                subject=form.get("subject", ""),
                body=form.get("body", ""),
                followup_1=form.get("followup_1", ""),
                followup_2=form.get("followup_2", ""),
                followup_3=form.get("followup_3", ""),
            )
        except ValidationError as error:
            raise HTTPException(
                status_code=400, detail="All draft fields are required"
            ) from error
        connection = get_connection(resolved_database)
        try:
            lead = _require_pending_lead(connection, lead_id)
            try:
                _, context = _draft_context(connection, lead)
                validate_draft(draft, context)
            except (DraftValidationError, ValidationError) as error:
                raise HTTPException(
                    status_code=400,
                    detail=f"Edited draft did not pass validation: {error}",
                ) from error
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET email_subject = ?, email_body = ?,
                        followup_1 = ?, followup_2 = ?, followup_3 = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        draft.subject,
                        draft.body,
                        draft.followup_1,
                        draft.followup_2,
                        draft.followup_3,
                        lead_id,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'review', 'edited', 'Human edited validated draft')
                    """,
                    (lead_id,),
                )
        finally:
            connection.close()
        return RedirectResponse("/review", status_code=303)

    @app.post(
        "/review/bulk-approve",
        dependencies=[Depends(authenticate)],
    )
    async def bulk_approve(request: Request) -> RedirectResponse:
        form = await _form_data(request)
        _require_csrf(form, app_settings.review_password.get_secret_value())
        connection = get_connection(resolved_database)
        approved_count = 0
        try:
            leads = connection.execute(
                """
                SELECT * FROM leads
                WHERE review_status = 'pending' AND email_status = 'valid'
                  AND score >= 3 AND personalized_at IS NOT NULL
                ORDER BY score DESC, id
                """
            ).fetchall()
            for lead in leads:
                try:
                    draft, context = _draft_context(connection, lead)
                    validate_draft(draft, context)
                except (DraftValidationError, ValidationError):
                    continue
                with connection:
                    connection.execute(
                        """
                        UPDATE leads SET review_status = 'approved',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (lead["id"],),
                    )
                    connection.execute(
                        """
                        INSERT INTO pipeline_events
                            (lead_id, stage, outcome, details)
                        VALUES (?, 'review', 'approved', 'Bulk approval; score >= 3')
                        """,
                        (lead["id"],),
                    )
                approved_count += 1
        finally:
            connection.close()
        return RedirectResponse(
            f"/review?bulk_approved={approved_count}",
            status_code=303,
        )

    return app
