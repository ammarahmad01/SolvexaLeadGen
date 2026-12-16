# Solvexa Lead Generation and Outreach System Build Plan

## System summary

Solvexa LeadGen is a Python application that discovers US real estate agencies,
enriches and verifies business contacts, audits agency websites, scores and
personalizes eligible leads, and places reviewed drafts into a controlled Gmail
sequence. SQLite is the single source of truth for pipeline and sender data.
Mock integrations make the workflow testable without API keys, while explicit
review and send safeguards prevent accidental real outreach.

## Conflicts, gaps, and decisions

1. **Database mismatch:** the architecture sketch uses Postgres-style types and
   the sender starter uses SQLite. Use SQLite through one database module, with
   versioned migrations. Store portable values (ISO timestamps and JSON text)
   and include pipeline, audit, review, sender, suppression, and send history
   fields in a coherent schema.
2. **CSV contract:** the architecture defines the exact `ready_to_send.csv`
   columns while the sender importer reads a subset. Use the architecture's
   exact column order and names; the importer will accept those columns and
   ignore the extra context fields.
3. **Sender choice:** the architecture recommends Instantly/Smartlead but
   allows Gmail as an option; the build prompt requires Gmail API. Implement
   Gmail API only, and follow the sender guide's threading, footer, unsubscribe,
   window, delay, and bounce safeguards.
4. **Send caps:** the sender guide ramps from 25 to 35 to 45 per day. Preserve
   that ramp as the defaults, permit configuration only up to the prompt's hard
   maximum of 50, and require both `DRY_RUN=false` and `--confirm-send` for live
   sends.
5. **Email length:** the architecture personalization template says under 90
   words; the later phase requirements say under 100. Use the stricter
   architecture limit (under 90) for generated initial emails.
6. **Outreach readiness:** a real postal address is required by CAN-SPAM, but
   none is supplied. Keep it unset in `.env.example`, do not invent one, and
   refuse live sending until configured. Drafts remain reviewable in mock and
   dry-run workflows.
7. **Discovery scope:** the prompt calls for official Google Places and Apollo
   APIs, with Apollo/Hunter and agency-owned pages for enrichment. Do not scrape
   LinkedIn. Treat other directory sources mentioned in the architecture as
   out of v1 scope unless explicitly added later.
8. **Database identity:** source notes suggest domain-level deduplication but
   the sender imports contacts by unique email. Keep a canonical agency domain
   and one decision-maker lead per domain in the v1 pipeline; preserve email
   uniqueness and record source/timestamps.
9. **Audits are signals:** missing scripts/features and performance findings
   must be represented as observed signals, never asserted as certainty in
   generated email copy. Only audit-backed facts may be included.
10. **Configuration and compliance:** secrets come only from environment
    settings; credentials, database files, exports, logs, and `.env` stay out
    of version control. Suppression must be checked before every send.
11. **Time zones:** the starter maps states to a single time zone, although
    several US states span zones. Use a documented state mapping for v1 and
    prefer a city-derived zone where reliable; do not send outside 9:00-16:00
    local weekdays when the zone can be resolved.

## Final folder structure

```text
solvexa-leadgen/
  .github/
    copilot-instructions.md
  config/
    targets.yaml
  docs/
    BUILD_PLAN.md
    solvexa_lead_gen_architecture.md
    solvexa_gmail_api_sender.md
  src/
    solvexa_leadgen/
      __init__.py
      config.py
      db.py
      logging_config.py
      models.py
      cli.py
      sources/
      enrich/
      verify/
      audit/
      export/
      review/
      personalize.py
      send/
      reporting.py
  tests/
    fixtures/
    test_config.py
    test_db.py
    test_sources.py
    test_enrichment.py
    test_verification.py
    test_audit.py
    test_scoring.py
    test_export.py
    test_personalize.py
    test_review.py
    test_sender.py
    test_replies.py
    test_reporting.py
    test_pipeline.py
  .env.example
  .gitignore
  Dockerfile
  docker-compose.yml
  pyproject.toml
  README.md
```

## Build phases

### Phase 1: Foundation

Create `pyproject.toml`, `.gitignore`, `.env.example`, `Dockerfile`,
`docker-compose.yml`, README skeleton, and `config/targets.yaml`. Implement
`config.py`, `models.py`, `db.py` with versioned SQLite migrations, and
`logging_config.py`. Add `tests/test_config.py` and `tests/test_db.py`.

### Phase 2: Discovery and enrichment (completed)

Add API interfaces and mock/real clients under `sources/` and `enrich/`,
realistic fixtures under `tests/fixtures/`, and focused tests for Google Places,
Apollo, Hunter, robots-aware agency website contact discovery, and deduplication.

Implemented using Google Places (New), Apollo, and Hunter API clients, with
fixture-selected mocks under `MOCK_APIS=true`. Website discovery fetches
robots-permitted same-origin pages using a clear User-Agent and a per-host delay.
The pipeline records discovery/contact source metadata and timestamps, and
deduplicates persisted agencies by domain/place ID.

### Phase 3: Verification, audit, scoring, export (completed)

Add verifier and PageSpeed clients, website checks and technology detection,
scoring, and the CSV exporter. Ensure the three date-stamped exports are
produced and `ready_to_send.csv` has the architecture's exact columns. Add
verification, audit, scoring, and export tests.

Implemented ZeroBounce and Google PageSpeed clients with fixture-backed mocks,
robots-aware homepage checks, technology detection, database runners, scoring,
and all three date-stamped CSV exports. The ready-to-send export uses the exact
architecture column order and includes only valid, score-qualified, approved
leads.

### Phase 4: Personalization and review (completed)

Add Claude-backed personalization and strict output validation, plus FastAPI
review routes/templates for pending drafts, edit/approve/reject, and bulk
approval. Add mock-API validation and review tests.

Implemented audit-grounded Claude personalization with strict under-90-word
copy validation, bounded retries, and manual-review routing. Added a
password-protected FastAPI review queue with validated edits, individual
approval/rejection, and score-qualified bulk approval. Fixture-backed tests
cover draft validation, persistence, pending review status, and queue actions.

### Phase 5: Sender (completed)

Port Gmail OAuth, plain-text mail building, CSV import, safe sending, replies,
and suppression into `send/`. Enforce dry-run defaults, explicit confirmation
for live sends, caps, timing, threading, footer/header, and pause rules. Mock
Gmail in tests.

Implemented Gmail OAuth, text-only messages with an address/opt-out footer,
validated ready-to-send CSV imports, guarded sending, and reply/bounce/opt-out
processing. Sending uses the configured cap ramp, weekday state-timezone window,
follow-up schedule, threading headers, random delays, suppression checks, and
the 5% bounce pause. Tests use an in-memory Gmail service mock.

### Phase 6: Reporting, scheduling, and hardening

Add CLI/reporting and dashboard views, scheduling documentation and Docker
operations, reply alerts, setup/troubleshooting/compliance documentation, and
an end-to-end mock/dry-run pipeline test.

Implemented the Typer CLI, shared SQLite report statistics, authenticated
dashboard, optional reply-alert emails, and an end-to-end mock pipeline through
dry-run sending. The CLI `run-all` stops at export and never approves or sends.
README now documents commands, scheduling, Docker's review-app-only scope,
provider API-key setup, Gmail OAuth, first-run and daily-review routines,
troubleshooting, and compliance checks. Focused and full test suites, Ruff
linting, and formatting checks pass.

## Decisions

- Implement in bounded phases and stop at each phase boundary for review.
- Use the stricter under-90-word initial-email limit.
- No live send is possible without an explicitly configured real business
  address, `DRY_RUN=false`, and the CLI confirmation flag.
- Keep external services behind interfaces and use deterministic fixtures in
  mock mode; no API keys are needed for Phase 1.
- Treat only ZeroBounce `valid` results as valid; invalid, disposable, and
  catch-all outcomes do not enter verified exports.
- Flag mobile performance scores below 50 as `slow_mobile`; do not infer missing
  findings when a page fetch is blocked by `robots.txt`.
- Derive recent activity only from a Google Places review published in the last
  90 days; a review count by itself does not qualify.
- Keep sender state in the shared SQLite leads table. CSV imports must match
  unchanged, already-approved records, so editing an export cannot bypass review.
- Use the sender guide's state-to-timezone mapping; do not send when a state
  cannot be resolved. For states spanning time zones, send only during hours
  that fit the configured window in all mapped zones. Preserve the sender's
  20-contact minimum before pausing for bounce rate, then pause only when the
  configured threshold is exceeded.
