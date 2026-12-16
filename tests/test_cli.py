import csv
import logging
from datetime import UTC, datetime
from pathlib import Path

from typer.testing import CliRunner

from solvexa_leadgen import cli
from solvexa_leadgen.config import get_settings
from solvexa_leadgen.db import get_connection

runner = CliRunner()


def test_run_all_exports_and_dry_run_send_work_end_to_end(
    tmp_path: Path,
    monkeypatch,
    caplog,
) -> None:
    database_path = tmp_path / "pipeline.db"
    exports_root = tmp_path / "exports"
    monkeypatch.setenv("MOCK_APIS", "true")
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    monkeypatch.setenv("ALERT_EMAIL", "")
    monkeypatch.setattr(cli, "configure_logging", lambda _log_dir: None)
    caplog.set_level(logging.INFO, logger="solvexa_leadgen.send.sender")
    get_settings.cache_clear()

    try:
        run = runner.invoke(
            cli.app,
            [
                "run-all",
                "--database-path",
                str(database_path),
                "--targets",
                str(Path("config/targets.yaml").resolve()),
                "--exports-root",
                str(exports_root),
            ],
        )
        assert run.exit_code == 0, run.output
        assert "Run complete" in run.output

        export_directory = next(exports_root.iterdir())
        raw_csv = export_directory / "raw_leads.csv"
        verified_csv = export_directory / "verified_leads.csv"
        ready_csv = export_directory / "ready_to_send.csv"
        assert raw_csv.is_file()
        assert verified_csv.is_file()
        assert ready_csv.is_file()

        connection = get_connection(database_path)
        try:
            candidate = connection.execute(
                """
                SELECT id FROM leads
                WHERE email_status = 'valid' AND score >= 2
                  AND personalized_at IS NOT NULL AND email_body <> ''
                ORDER BY id LIMIT 1
                """
            ).fetchone()
            assert candidate is not None
            connection.execute(
                "UPDATE leads SET review_status = 'approved' WHERE id = ?",
                (candidate["id"],),
            )
            connection.commit()
        finally:
            connection.close()

        export_result = runner.invoke(
            cli.app,
            [
                "export",
                "--database-path",
                str(database_path),
                "--exports-root",
                str(exports_root),
            ],
        )
        assert export_result.exit_code == 0, export_result.output
        with ready_csv.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        assert len(rows) == 1

        import_result = runner.invoke(
            cli.app,
            ["import-csv", str(ready_csv), "--database-path", str(database_path)],
        )
        assert import_result.exit_code == 0, import_result.output
        assert "Queued 1; skipped 0" in import_result.output

        real_send_due = cli.send_due

        def fixed_time_send_due(*args, **kwargs):
            kwargs["now"] = datetime(2026, 1, 12, 18, 0, tzinfo=UTC)
            return real_send_due(*args, **kwargs)

        monkeypatch.setattr(cli, "send_due", fixed_time_send_due)
        send_result = runner.invoke(
            cli.app,
            ["send", "--dry-run", "--database-path", str(database_path)],
        )
        assert send_result.exit_code == 0, send_result.output
        assert "WOULD SEND: 1" in send_result.output

        assert "WOULD SEND: step 1 to " in caplog.text

        report_result = runner.invoke(
            cli.app,
            ["report", "--database-path", str(database_path)],
        )
        assert report_result.exit_code == 0, report_result.output
        assert "Leads found:" in report_result.output
    finally:
        get_settings.cache_clear()


def test_cli_exposes_expected_commands() -> None:
    result = runner.invoke(cli.app, ["--help"])

    assert result.exit_code == 0
    for command in (
        "discover",
        "enrich",
        "verify",
        "audit",
        "score",
        "personalize",
        "review",
        "export",
        "import-csv",
        "send",
        "replies",
        "report",
        "run-all",
    ):
        assert command in result.output
