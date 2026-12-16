# Solvexa LeadGen

Python 3.11+ lead generation and reviewed email outreach system. The pipeline
discovers agencies, enriches and verifies business contacts, audits agency
websites, scores eligible leads, drafts audit-grounded email copy, and exports
CSV files. Human approval is required before sending. SQLite is the shared
source of truth for pipeline, review, and sender data.

## Setup

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

The defaults `MOCK_APIS=true` and `DRY_RUN=true` keep development non-sending.
Set a strong `REVIEW_PASSWORD` before starting the review app. Configure
external-service API keys in `.env` only when using those services; never commit
`.env`, OAuth credentials, tokens, database files, exports, or logs.

Edit `config/targets.yaml` to change discovery targets. The application stores
its database at `data/solvexa.db`, logs to `logs/`, and writes date-stamped
exports to `exports/YYYY-MM-DD/` by default. Override paths with the CLI options
shown by `leadgen <command> --help`.

## API credentials

API credentials are needed only for live integrations. Keep `MOCK_APIS=true`
for a complete fixture-backed run without external credentials. When preparing
live API access, create credentials with the provider and put them in the
matching `.env` setting. Do not paste keys into source files, command history,
or support tickets.

| Integration | Where to create credentials | `.env` setting |
| --- | --- | --- |
| Google Places | Enable Places API (New) in a Google Cloud project, configure billing as required by Google, then create an API key restricted to the API. See [Places API key setup](https://developers.google.com/maps/documentation/places/web-service/get-api-key) and [Google Cloud credentials](https://console.cloud.google.com/apis/credentials). | `GOOGLE_PLACES_API_KEY` |
| Apollo | In Apollo, open **Settings > Integrations > API Keys**, create a scoped key for the endpoints used by your account, and copy it securely. See [Apollo's key instructions](https://docs.apollo.io/docs/create-api-key). | `APOLLO_API_KEY` |
| Hunter | Create or copy a key in the **API** section of your Hunter account. See [Hunter API help](https://help.hunter.io/en/articles/1970956-hunter-api). | `HUNTER_API_KEY` |
| ZeroBounce | Create an API key in the API Keys section of your ZeroBounce account. See [ZeroBounce key management](https://www.zerobounce.net/docs/api-dashboard/keys-management). | `ZEROBOUNCE_API_KEY` |
| Google PageSpeed Insights | Optional. A key is recommended for frequent automated calls. Create a key in Google Cloud and enable PageSpeed Insights API for that project. See [PageSpeed Insights API setup](https://developers.google.com/speed/docs/insights/v5/get-started). | `PAGESPEED_API_KEY` |
| Anthropic | Create a Developer API key in the [Claude Console API keys page](https://platform.claude.com/settings/keys), then select a currently supported model ID from the [model documentation](https://platform.claude.com/docs/en/about-claude/models/overview). | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` |

Use separate, API-restricted Google keys where practical. The Google Places,
Apollo, and Hunter keys are required when `MOCK_APIS=false`; ZeroBounce and
Anthropic credentials are also needed for verification and personalization.
PageSpeed is optional. Some providers may require a paid plan or account
permissions for the API endpoints this pipeline uses; check the linked provider
documentation and account terms before running production queries.

Gmail uses OAuth rather than an API key. Follow the [Gmail sender setup guide](docs/solvexa_gmail_api_sender.md)
to enable Gmail API and create a Desktop OAuth client in Google Cloud. Download
its JSON file to `secrets/credentials.json`, then authorize the sender:

```powershell
python -m solvexa_leadgen.send.auth
```

The resulting token is stored at `secrets/token.json` by default. Override
these paths with `GMAIL_CREDENTIALS_PATH` and `GMAIL_TOKEN_PATH`. Keep the
OAuth client and token private and out of version control.

## CLI workflow

The installed `leadgen` command provides these operations:

| Command | Purpose |
| --- | --- |
| `leadgen discover` | Find agencies for the configured targets. |
| `leadgen enrich` | Find decision-maker contacts. |
| `leadgen verify` | Verify stored email addresses. |
| `leadgen audit` | Audit agency websites. |
| `leadgen score` | Score persisted leads. |
| `leadgen personalize` | Create audit-grounded drafts for human review. |
| `leadgen review` | Start the authenticated review and dashboard app. |
| `leadgen export` | Export raw, verified, and approved-ready CSVs. |
| `leadgen import-csv <path>` | Validate and queue an approved export against the shared database. |
| `leadgen send --dry-run` | Preview due sends without delivering email. |
| `leadgen replies` | Check Gmail threads, process suppression, and report replies. |
| `leadgen report` | Print pipeline and outreach metrics. |
| `leadgen run-all` | Run discovery through export; does not approve or send. |

Use `--database-path` to point any database-aware command to another SQLite
database. `--targets` and `--exports-root` are available on `discover`, `export`,
and `run-all` as applicable. Run `leadgen --help` or
`leadgen <command> --help` for the complete option list.

For a complete mock-mode pass:

```powershell
leadgen run-all
leadgen report
```

`run-all` creates drafts that remain subject to human approval. It does not
send email. The ready-to-send export includes only valid, score-qualified, and
approved leads. CSV import only accepts unchanged records that are already
approved in the shared database; an edited export cannot bypass review.

For the first run, leave `MOCK_APIS=true` and `DRY_RUN=true`, set
`REVIEW_PASSWORD`, and run the complete workflow above. Start `leadgen review`
in another terminal, sign in, inspect the drafts, and confirm the dashboard
loads. Then run `leadgen send --dry-run` to verify the sender path. Mock
fixtures are for testing only and must never be treated as real outreach
targets.

## Review dashboard

Start the app locally from the project directory:

```powershell
leadgen review --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/` for the review queue and
`http://127.0.0.1:8000/dashboard` for lead, send, reply, bounce, and opt-out
metrics. Both pages use HTTP Basic authentication with username `reviewer` and
the configured `REVIEW_PASSWORD`. The application fails closed when the
password is not configured. Do not expose the app directly to the public
internet; use an HTTPS reverse proxy and appropriate access controls.

## Gmail sending and reply processing

For Gmail OAuth setup and sender safeguards, see
[docs/solvexa_gmail_api_sender.md](docs/solvexa_gmail_api_sender.md). Store the
OAuth client file at `secrets/credentials.json` or set
`GMAIL_CREDENTIALS_PATH`; the token is saved under `secrets/`. Authorize with:

```powershell
python -m solvexa_leadgen.send.auth
```

Before any send, review and approve drafts in the web app, then check replies
and opt-outs:

```powershell
leadgen replies
leadgen send --dry-run
```

Reply alerts are optional; set `ALERT_EMAIL` to receive internal reply
notifications. The sender enforces daily caps (default ramp: 25/35/45), a
15-message per-run limit, weekday local-time windows, randomized delays,
follow-up timing, and suppression checks. Unknown state time zones are not sent.

Real delivery requires all of the following: valid Gmail authorization,
`DRY_RUN=false`, a real `BUSINESS_ADDRESS`, and the explicit `--confirm-send`
flag. Start with a small confirmed batch, for example
`leadgen send --limit 5 --confirm-send`. `--dry-run` always prevents delivery.
Review compliance obligations and the sender guide before enabling live
outreach.

## Scheduling and operations

Scheduling is external to the application. On Windows, create a Task Scheduler
task that runs from the project directory, invokes the activated environment's
`leadgen.exe`, and uses `run-all` for pipeline processing. Example action
arguments:

```text
run-all
```

On a Linux host, a cron entry can run the full pipeline daily (replace the
paths with the deployment's absolute paths):

```cron
0 6 * * 1-5 cd /opt/solvexa-leadgen && /opt/solvexa-leadgen/.venv/bin/leadgen run-all >> /opt/solvexa-leadgen/logs/scheduled.log 2>&1
```

Schedule `leadgen replies` independently as appropriate for Gmail monitoring.
Do not schedule live sends until the sending safeguards and timing are
reviewed; never run overlapping pipeline or sender tasks against the same
database. Scheduling the pipeline does not approve drafts or send email.

Suggested daily operating routine:

1. Run `leadgen run-all` to refresh discoveries, enrichments, verification,
   audits, scores, drafts, and exports.
2. Open the review queue, inspect each draft against its audit findings, and
   approve or reject it. Do not approve copy that is inaccurate or uncompliant.
3. Run `leadgen replies` before any send to process replies, bounces, and
   opt-outs. Check the `ALERT_EMAIL` inbox if reply alerts are configured.
4. Run `leadgen report` and review the dashboard for sends, replies, bounces,
   and opt-outs. Investigate elevated bounces or paused sending before resuming.
5. Use `leadgen send --dry-run` to preview eligibility. Only separately enable
   live delivery after confirming the safeguards in the Gmail sender guide.

Docker Compose currently runs only the authenticated review web app on port
8000 and mounts `data/` and `logs/` from the host:

```powershell
docker compose up --build
```

It does not run a scheduler, CLI pipeline, or sender worker. Keep `.env`
available to Compose, set `REVIEW_PASSWORD`, and use an HTTPS reverse proxy
before remote access. The Docker image includes mock fixtures for
`MOCK_APIS=true`.

## Troubleshooting and compliance checklist

- **Review app authentication fails:** confirm `.env` is in the working
  directory and `REVIEW_PASSWORD` is set; restart the process after changing
  settings.
- **A service reports missing credentials:** configure that service's API key
  in `.env`, or keep `MOCK_APIS=true` for fixture-backed development.
- **A command cannot find data:** run it from the project directory or provide
  the same `--database-path` to commands sharing the dataset.
- **Sending is paused or no messages are due:** inspect `leadgen report`, run
  `leadgen replies`, and check approval, suppression, timing, and sender pause
  conditions before taking action.
- **Live sends are refused:** verify OAuth authorization, `DRY_RUN=false`, a
  real postal address in `BUSINESS_ADDRESS`, and `--confirm-send`.

Before enabling outreach, verify legal/compliance requirements for your
jurisdictions, use accurate sender identity and a real postal address, honor
opt-outs and suppression, review every draft, and monitor replies and bounce
rates. Never use mock data or test fixtures for live outreach.

See [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) for phase scope and design
decisions.
