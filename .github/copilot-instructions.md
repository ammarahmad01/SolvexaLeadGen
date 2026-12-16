# Project rules for Copilot

This repo is the Solvexa lead generation and outreach system. The design lives in
`docs/solvexa_lead_gen_architecture.md` and `docs/solvexa_gmail_api_sender.md`.
Follow them.

## Code style
- Python 3.11+, type hints on all functions, small modules, docstrings only where
  the intent is not obvious.
- Format and lint with ruff. Tests with pytest, one test file per module.
- External services (Google Places, Apollo, Hunter, verifier, PageSpeed, Claude,
  Gmail) must sit behind an interface with a mock implementation.

## Safety rules (never break these)
- DRY_RUN=true is the default. Never send real email in code paths used by tests.
- Never scrape LinkedIn.
- Never hardcode secrets. Use .env and keep .env.example up to date.
- Daily send cap must never exceed 50. Keep random delays, the lead-local send
  window, and the suppression check before every send.
- Never invent facts in generated emails. Use only audit data.
- Every email includes the business address and an opt-out line.

## Writing style for email copy and docs
- Plain, human, concise. No corporate jargon, no em dashes.

## Working style
- Build in phases. Run ruff and pytest at the end of each phase and report
  before continuing.
- When something is unclear, choose the safest option and note it in
  `docs/BUILD_PLAN.md` under "Decisions".
