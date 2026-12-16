"""SQLite connection and versioned schema migrations."""

import sqlite3
from pathlib import Path

from solvexa_leadgen.config import get_settings

Migration = tuple[str, ...]

MIGRATIONS: tuple[Migration, ...] = (
    (
        """
        CREATE TABLE leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company TEXT NOT NULL,
            website TEXT NOT NULL DEFAULT '',
            domain TEXT UNIQUE,
            city TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT '',
            first_name TEXT NOT NULL DEFAULT '',
            last_name TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            email TEXT UNIQUE,
            linkedin_url TEXT NOT NULL DEFAULT '',
            score INTEGER NOT NULL DEFAULT 0,
            email_subject TEXT NOT NULL DEFAULT '',
            email_body TEXT NOT NULL DEFAULT '',
            followup_1 TEXT NOT NULL DEFAULT '',
            followup_2 TEXT NOT NULL DEFAULT '',
            followup_3 TEXT NOT NULL DEFAULT '',
            review_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (review_status IN
                    ('pending', 'approved', 'rejected', 'needs_manual_review')),
            send_status TEXT NOT NULL DEFAULT 'queued'
                CHECK (send_status IN
                    ('queued', 'active', 'finished', 'replied', 'bounced',
                     'unsubscribed')),
            step INTEGER NOT NULL DEFAULT 0 CHECK (step BETWEEN 0 AND 4),
            thread_id TEXT,
            last_message_id TEXT,
            first_subject TEXT,
            last_sent_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE suppression (
            email TEXT PRIMARY KEY COLLATE NOCASE,
            reason TEXT NOT NULL,
            added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE sends (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER NOT NULL REFERENCES leads(id),
            step INTEGER NOT NULL CHECK (step BETWEEN 1 AND 4),
            gmail_message_id TEXT UNIQUE,
            sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "ALTER TABLE leads ADD COLUMN source TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE leads ADD COLUMN source_timestamp TEXT",
        "ALTER TABLE leads ADD COLUMN employee_count INTEGER",
        "ALTER TABLE leads ADD COLUMN recent_activity INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE leads ADD COLUMN email_status TEXT NOT NULL DEFAULT 'unknown'",
        "ALTER TABLE leads ADD COLUMN pagespeed_mobile INTEGER",
        "ALTER TABLE leads ADD COLUMN triggers TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE leads ADD COLUMN problem_summary TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE leads ADD COLUMN discovered_at TEXT",
        "ALTER TABLE leads ADD COLUMN enriched_at TEXT",
        "ALTER TABLE leads ADD COLUMN verified_at TEXT",
        "ALTER TABLE leads ADD COLUMN audited_at TEXT",
        "ALTER TABLE leads ADD COLUMN scored_at TEXT",
        "ALTER TABLE leads ADD COLUMN personalized_at TEXT",
        """
        CREATE TABLE audit_findings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
            check_name TEXT NOT NULL,
            observed INTEGER NOT NULL CHECK (observed IN (0, 1)),
            value TEXT NOT NULL DEFAULT '',
            details TEXT NOT NULL DEFAULT '',
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE pipeline_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
            stage TEXT NOT NULL,
            outcome TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX idx_leads_send_status ON leads(send_status)",
        "CREATE INDEX idx_leads_review_status ON leads(review_status)",
        "CREATE INDEX idx_sends_sent_at ON sends(sent_at)",
    ),
    (
        "ALTER TABLE leads ADD COLUMN place_id TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE leads ADD COLUMN office_address TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE leads ADD COLUMN phone TEXT NOT NULL DEFAULT ''",
        (
            "CREATE UNIQUE INDEX idx_leads_place_id ON leads(place_id) "
            "WHERE place_id <> ''"
        ),
    ),
    (
        "ALTER TABLE leads ADD COLUMN contact_source TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE leads ADD COLUMN email_source TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE leads ADD COLUMN linkedin_source TEXT NOT NULL DEFAULT ''",
    ),
    (
        "ALTER TABLE leads ADD COLUMN verification_source TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX idx_leads_email_status ON leads(email_status)",
    ),
)


def get_connection(database_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a row-addressable SQLite connection with foreign keys enabled."""
    resolved_path = Path(database_path or get_settings().database_path)
    resolved_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(resolved_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(database_path: Path | str | None = None) -> int:
    """Apply pending migrations and return the resulting schema version."""
    connection = get_connection(database_path)
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        applied = {
            row["version"]
            for row in connection.execute("SELECT version FROM schema_migrations")
        }
        for version, migration in enumerate(MIGRATIONS, start=1):
            if version in applied:
                continue
            with connection:
                for statement in migration:
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)", (version,)
                )
        return len(MIGRATIONS)
    finally:
        connection.close()


def current_schema_version(database_path: Path | str | None = None) -> int:
    """Return the latest applied migration, or zero for an uninitialized DB."""
    connection = get_connection(database_path)
    try:
        table_exists = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'schema_migrations'
            """
        ).fetchone()
        if table_exists is None:
            return 0
        row = connection.execute(
            "SELECT MAX(version) AS version FROM schema_migrations"
        ).fetchone()
        return int(row["version"] or 0)
    finally:
        connection.close()
