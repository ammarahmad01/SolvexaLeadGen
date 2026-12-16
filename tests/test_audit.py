from pathlib import Path

import httpx

from solvexa_leadgen.audit.pagespeed import (
    GooglePageSpeedClient,
    MockPageSpeedClient,
)
from solvexa_leadgen.audit.runner import audit_leads
from solvexa_leadgen.audit.site_checks import (
    MockHTMLPageFetcher,
    RobotsAwareHTMLFetcher,
    WebsiteAuditor,
)
from solvexa_leadgen.db import get_connection, initialize_database

FIXTURES = Path(__file__).parent / "fixtures"


def test_google_pagespeed_maps_mobile_score() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["strategy"] == "mobile"
        assert request.url.params["category"] == "performance"
        return httpx.Response(
            200,
            json={"lighthouseResult": {"categories": {"performance": {"score": 0.38}}}},
        )

    client = GooglePageSpeedClient(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    assert client.analyze_mobile("https://example.com").score == 38


def test_auditor_emits_only_evidence_backed_triggers() -> None:
    pagespeed = MockPageSpeedClient(FIXTURES / "pagespeed.json")
    fetcher = MockHTMLPageFetcher(FIXTURES / "website_html.json")
    auditor = WebsiteAuditor(pagespeed, fetcher, current_year=2026)

    cedar = auditor.audit("https://cedarhouserealty.com")
    pine = auditor.audit("https://pinepeak.example")

    assert cedar.pagespeed_mobile == 38
    assert cedar.triggers == [
        "slow_mobile",
        "no_chat",
        "no_booking",
        "outdated_copyright",
        "no_crm_tracking",
        "contact_form_only",
    ]
    assert "2021" in cedar.problem_summary
    assert pine.pagespeed_mobile == 74
    assert pine.triggers == []
    assert (
        next(finding for finding in pine.findings if finding.check_name == "cms").value
        == "WordPress"
    )


def test_audit_runner_persists_findings_and_triggers(tmp_path: Path) -> None:
    database_path = tmp_path / "audit.db"
    initialize_database(database_path)
    connection = get_connection(database_path)
    try:
        connection.execute(
            """
            INSERT INTO leads (company, website, domain)
            VALUES (?, ?, ?)
            """,
            (
                "Cedar House Realty",
                "https://cedarhouserealty.com",
                "cedarhouserealty.com",
            ),
        )
        connection.commit()
    finally:
        connection.close()

    auditor = WebsiteAuditor(
        MockPageSpeedClient(FIXTURES / "pagespeed.json"),
        MockHTMLPageFetcher(FIXTURES / "website_html.json"),
        current_year=2026,
    )
    assert audit_leads(auditor, database_path) == 1

    connection = get_connection(database_path)
    try:
        lead = connection.execute(
            "SELECT pagespeed_mobile, triggers, problem_summary, audited_at FROM leads"
        ).fetchone()
        findings = connection.execute(
            "SELECT check_name, observed FROM audit_findings"
        ).fetchall()
    finally:
        connection.close()
    assert lead["pagespeed_mobile"] == 38
    assert "slow_mobile" in lead["triggers"]
    assert lead["audited_at"]
    assert any(row["check_name"] == "no_chat" and row["observed"] for row in findings)


def test_audit_does_not_evaluate_pages_when_robots_disallows_homepage() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /")
        raise AssertionError("disallowed homepage should not be requested")

    class UnexpectedPageSpeed:
        def analyze_mobile(self, website: str):
            raise AssertionError("PageSpeed must not run when robots disallows fetch")

    fetcher = RobotsAwareHTMLFetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        minimum_interval=0,
    )
    result = WebsiteAuditor(UnexpectedPageSpeed(), fetcher, current_year=2026).audit(
        "https://example.com"
    )

    assert requests == ["/robots.txt"]
    assert result.pagespeed_mobile is None
    assert result.triggers == []
