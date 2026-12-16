"""Typer command-line interface for the Solvexa lead pipeline."""
# ruff: noqa: B008

from pathlib import Path

import typer
import uvicorn

from solvexa_leadgen.audit.runner import audit_leads
from solvexa_leadgen.clients import (
    build_email_verifier,
    build_lead_clients,
    build_personalization_client,
    build_website_auditor,
)
from solvexa_leadgen.config import get_settings
from solvexa_leadgen.export.csv_export import export_csvs
from solvexa_leadgen.logging_config import configure_logging
from solvexa_leadgen.models import load_targets
from solvexa_leadgen.personalize import personalize_leads
from solvexa_leadgen.pipeline import (
    discover_agencies,
    enrich_agencies,
    save_discovered_agencies,
)
from solvexa_leadgen.reporting import get_report_stats
from solvexa_leadgen.review.app import create_review_app
from solvexa_leadgen.score import score_leads
from solvexa_leadgen.send.auth import get_gmail_service
from solvexa_leadgen.send.import_csv import import_ready_to_send
from solvexa_leadgen.send.replies import check_threads, inbox_optouts
from solvexa_leadgen.send.sender import send_due
from solvexa_leadgen.verify.runner import verify_leads

app = typer.Typer(
    name="leadgen",
    help="Discover, review, and safely contact Solvexa leads.",
    no_args_is_help=True,
)


@app.callback()
def configure_cli() -> None:
    """Set up application logging for CLI commands."""
    settings = get_settings()
    configure_logging(settings.log_dir)


def _database_path(database_path: Path | None) -> Path:
    return database_path or get_settings().database_path


@app.command()
def discover(
    database_path: Path | None = typer.Option(None, "--database-path"),
    targets: Path = typer.Option(Path("config/targets.yaml"), "--targets"),
) -> None:
    """Find agencies using configured discovery sources."""
    settings = get_settings()
    target_config = load_targets(targets)
    places = build_lead_clients(settings).places
    agencies = discover_agencies(target_config, places)
    saved = save_discovered_agencies(agencies, _database_path(database_path))
    typer.echo(f"Found {len(agencies)} agencies; added {saved} new leads.")


@app.command()
def enrich(
    database_path: Path | None = typer.Option(None, "--database-path"),
    targets: Path = typer.Option(Path("config/targets.yaml"), "--targets"),
) -> None:
    """Find and save decision-maker contact details."""
    settings = get_settings()
    target_config = load_targets(targets)
    clients = build_lead_clients(settings)
    count = enrich_agencies(
        clients.apollo,
        clients.hunter,
        clients.site_contacts,
        target_config.titles,
        _database_path(database_path),
    )
    typer.echo(f"Enriched {count} leads.")


@app.command()
def verify(database_path: Path | None = typer.Option(None, "--database-path")) -> None:
    """Verify stored email addresses."""
    settings = get_settings()
    count = verify_leads(
        build_email_verifier(settings),
        _database_path(database_path),
    )
    typer.echo(f"Verified {count} email addresses.")


@app.command()
def audit(database_path: Path | None = typer.Option(None, "--database-path")) -> None:
    """Audit stored agency websites."""
    settings = get_settings()
    count = audit_leads(
        build_website_auditor(settings),
        _database_path(database_path),
    )
    typer.echo(f"Audited {count} agency websites.")


@app.command()
def score(database_path: Path | None = typer.Option(None, "--database-path")) -> None:
    """Score all persisted leads."""
    count = score_leads(_database_path(database_path))
    typer.echo(f"Scored {count} leads.")


@app.command()
def personalize(
    database_path: Path | None = typer.Option(None, "--database-path"),
) -> None:
    """Draft validated audit-grounded email copy."""
    settings = get_settings()
    count = personalize_leads(
        build_personalization_client(settings),
        _database_path(database_path),
    )
    typer.echo(f"Created {count} drafts; all remain subject to human review.")


@app.command()
def review(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8000, "--port", min=1, max=65535),
    database_path: Path | None = typer.Option(None, "--database-path"),
) -> None:
    """Start the authenticated review and dashboard web app."""
    settings = get_settings()
    uvicorn.run(
        create_review_app(_database_path(database_path), settings),
        host=host,
        port=port,
    )


@app.command()
def export(
    database_path: Path | None = typer.Option(None, "--database-path"),
    exports_root: Path = typer.Option(Path("exports"), "--exports-root"),
) -> None:
    """Export raw, verified, and approved-ready CSV files."""
    files = export_csvs(exports_root, _database_path(database_path))
    typer.echo(f"Exported CSVs to {files.ready_to_send.parent}.")


@app.command("import-csv")
def import_csv(
    path: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    database_path: Path | None = typer.Option(None, "--database-path"),
) -> None:
    """Validate a ready-to-send export against the shared approved queue."""
    summary = import_ready_to_send(path, _database_path(database_path))
    typer.echo(f"Queued {summary.queued}; skipped {summary.skipped}.")


@app.command()
def send(
    dry_run: bool = typer.Option(False, "--dry-run", help="Force a no-send run."),
    limit: int | None = typer.Option(None, "--limit", min=1, max=50),
    confirm_send: bool = typer.Option(
        False,
        "--confirm-send",
        help="Required with DRY_RUN=false before real delivery.",
    ),
    database_path: Path | None = typer.Option(None, "--database-path"),
) -> None:
    """Send due approved emails, or preview them in safe dry-run mode."""
    result = send_due(
        database_path=_database_path(database_path),
        limit=limit,
        dry_run=True if dry_run else None,
        confirm_send=confirm_send,
    )
    if result.paused_reason:
        typer.echo(f"PAUSED: {result.paused_reason}")
    elif result.dry_run:
        typer.echo(
            f"WOULD SEND: {result.planned}; daily cap {result.daily_cap}, "
            f"already sent {result.sent_today}."
        )
    else:
        typer.echo(
            f"SENT: {result.sent}; daily cap {result.daily_cap}, "
            f"already sent before run {result.sent_today}."
        )


@app.command()
def replies(database_path: Path | None = typer.Option(None, "--database-path")) -> None:
    """Check threads, report replies, and suppress bounces and opt-outs."""
    settings = get_settings()
    service = get_gmail_service(settings)
    resolved_database = _database_path(database_path)
    result = check_threads(
        service,
        resolved_database,
        sender_email=settings.sender_email,
        settings=settings,
    )
    inbox_count = inbox_optouts(
        service,
        resolved_database,
        sender_email=settings.sender_email,
    )
    typer.echo(
        f"Replies {result.replies}, bounces {result.bounces}, "
        f"thread opt-outs {result.opt_outs}, inbox opt-outs {inbox_count}, "
        f"alert failures {result.alert_failures}."
    )


@app.command()
def report(database_path: Path | None = typer.Option(None, "--database-path")) -> None:
    """Print pipeline and outreach metrics."""
    stats = get_report_stats(_database_path(database_path))
    typer.echo(f"Leads found:      {stats.leads_found}")
    typer.echo(f"Verified:         {stats.verified}")
    typer.echo(f"Approved:         {stats.approved}")
    typer.echo(f"Contacted leads:  {stats.contacted}")
    typer.echo(f"Emails sent:      {stats.emails_sent}")
    typer.echo(f"Replies:          {stats.replied} ({stats.reply_rate:.1%})")
    typer.echo(f"Bounces:          {stats.bounced} ({stats.bounce_rate:.1%})")
    typer.echo(f"Opt-outs:         {stats.opted_out} ({stats.opt_out_rate:.1%})")


@app.command("run-all")
def run_all(
    database_path: Path | None = typer.Option(None, "--database-path"),
    targets: Path = typer.Option(Path("config/targets.yaml"), "--targets"),
    exports_root: Path = typer.Option(Path("exports"), "--exports-root"),
) -> None:
    """Run discovery through export without approving or sending any email."""
    settings = get_settings()
    target_config = load_targets(targets)
    resolved_database = _database_path(database_path)
    lead_clients = build_lead_clients(settings)
    agencies = discover_agencies(target_config, lead_clients.places)
    saved = save_discovered_agencies(agencies, resolved_database)
    enriched = enrich_agencies(
        lead_clients.apollo,
        lead_clients.hunter,
        lead_clients.site_contacts,
        target_config.titles,
        resolved_database,
    )
    verified = verify_leads(
        build_email_verifier(settings),
        resolved_database,
    )
    audited = audit_leads(
        build_website_auditor(settings),
        resolved_database,
    )
    scored = score_leads(resolved_database)
    drafts = personalize_leads(
        build_personalization_client(settings),
        resolved_database,
    )
    files = export_csvs(exports_root, resolved_database)
    typer.echo(
        f"Run complete: discovered {len(agencies)} ({saved} new), enriched "
        f"{enriched}, verified {verified}, audited {audited}, scored {scored}, "
        f"drafted {drafts}. CSVs: {files.ready_to_send.parent}"
    )


def main() -> None:
    """Invoke the Typer application."""
    app()


if __name__ == "__main__":
    main()
