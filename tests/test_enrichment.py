from pathlib import Path

import httpx

from solvexa_leadgen.clients import build_lead_clients
from solvexa_leadgen.config import Settings
from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.enrich.site_contacts import (
    USER_AGENT,
    SiteContactFinder,
    _contact_from_lines,
)
from solvexa_leadgen.models import TargetConfig
from solvexa_leadgen.pipeline import (
    discover_agencies,
    enrich_agencies,
    save_discovered_agencies,
)
from solvexa_leadgen.sources.google_places import Agency

FIXTURES = Path(__file__).parent / "fixtures"


def test_discovery_deduplicates_by_domain_and_honors_limit() -> None:
    agency = Agency(
        place_id="one",
        company="Example Realty",
        website="https://example.com",
        domain="example.com",
        city="Austin",
    )

    class DuplicatePlaces:
        def search(self, query: str, city: str) -> list[Agency]:
            return [agency, agency]

    results = discover_agencies(
        TargetConfig(
            niche="real estate",
            cities=["Austin"],
            search_terms=["brokerage", "agency"],
            daily_lead_limit=1,
        ),
        DuplicatePlaces(),
    )

    assert len(results) == 1


def test_discovery_and_enrichment_persist_with_source_and_timestamps(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "leads.db"
    settings = Settings(_env_file=None, mock_apis=True)
    clients = build_lead_clients(settings, FIXTURES)
    targets = TargetConfig(
        niche="real estate",
        cities=["Austin", "Dallas"],
        search_terms=["real estate agency"],
        titles=["Broker", "Owner", "Managing Broker"],
        daily_lead_limit=10,
    )

    agencies = discover_agencies(targets, clients.places)
    assert save_discovered_agencies(agencies, db_path) == 2
    assert save_discovered_agencies(agencies, db_path) == 0
    assert (
        enrich_agencies(
            clients.apollo,
            clients.hunter,
            clients.site_contacts,
            targets.titles,
            db_path,
        )
        == 2
    )

    connection = get_connection(db_path)
    try:
        rows = connection.execute(
            """
            SELECT company, first_name, last_name, title, email, linkedin_url,
                   source, contact_source, email_source, linkedin_source,
                   source_timestamp, discovered_at, enriched_at
            FROM leads ORDER BY company
            """
        ).fetchall()
    finally:
        connection.close()

    cedar = next(row for row in rows if row["company"] == "Cedar House Realty")
    pine = next(row for row in rows if row["company"] == "Pine & Peak Brokerage")
    assert cedar["email"] == "maya@cedarhouserealty.com"
    assert cedar["linkedin_url"].startswith("https://www.linkedin.com/")
    assert cedar["source"] == "google_places"
    assert cedar["contact_source"] == "apollo"
    assert cedar["email_source"] == "hunter"
    assert cedar["linkedin_source"] == "apollo"
    assert cedar["source_timestamp"] and cedar["discovered_at"] and cedar["enriched_at"]
    assert pine["first_name"] == "Evan"
    assert pine["email"] == "evan@pinepeak.example"
    assert pine["linkedin_url"].startswith("https://www.linkedin.com/")
    assert pine["contact_source"] == "website"
    assert pine["email_source"] == "hunter"
    assert pine["linkedin_source"] == "website"


def test_database_schema_migration_adds_external_agency_identity(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "schema.db"
    assert initialize_database(database_path) == 5
    connection = get_connection(database_path)
    try:
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(leads)")
        }
        assert {"place_id", "office_address", "phone"} <= columns
    finally:
        connection.close()


def test_site_contact_finder_respects_robots_and_uses_clear_user_agent() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert request.headers["User-Agent"] == USER_AGENT
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow: /team\nDisallow: /about",
            )
        if request.url.path == "/":
            return httpx.Response(
                200,
                text=(
                    '<a href="/team">Our team</a>'
                    '<a href="https://www.linkedin.com/company/example">LinkedIn</a>'
                ),
            )
        return httpx.Response(
            200,
            text="<p>Jordan Lee - Owner</p><p>jordan@example.com</p>",
        )

    waits: list[float] = []
    finder = SiteContactFinder(
        client=httpx.Client(
            transport=httpx.MockTransport(handler),
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        ),
        minimum_interval=1,
        sleep=waits.append,
    )
    contacts = finder.find_contacts("https://example.com")

    assert calls == ["https://example.com/robots.txt", "https://example.com"]
    assert contacts == []
    assert len(waits) == 1
    assert waits[0] > 0


def test_site_contact_finder_extracts_names_and_linkedin_from_allowed_site() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if request.url.path == "/":
            return httpx.Response(
                200,
                text='<a href="/team">Team</a>',
            )
        if request.url.path == "/team":
            return httpx.Response(
                200,
                text=(
                    "<p>Jordan Lee - Owner - jordan@example.com</p>"
                    '<a href="https://www.linkedin.com/company/example">LinkedIn</a>'
                ),
            )
        return httpx.Response(200, text="")

    finder = SiteContactFinder(
        client=httpx.Client(
            transport=httpx.MockTransport(handler),
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        ),
        minimum_interval=0,
        sleep=lambda _: None,
    )
    contacts = finder.find_contacts("https://example.com")

    assert contacts[0].first_name == "Jordan"
    assert contacts[0].last_name == "Lee"
    assert contacts[0].title == "Owner"
    assert contacts[0].email == "jordan@example.com"
    assert contacts[0].linkedin_url == "https://www.linkedin.com/company/example"


def test_site_parser_does_not_assign_a_general_email_to_a_named_contact() -> None:
    contacts = _contact_from_lines(
        ["Jordan Lee - Owner", "info@example.com"],
        ["info@example.com"],
        "",
    )

    assert len(contacts) == 1
    assert contacts[0].first_name == "Jordan"
    assert contacts[0].email == ""
