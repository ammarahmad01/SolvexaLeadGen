"""Discovery and enrichment orchestration with SQLite persistence."""

from datetime import UTC, datetime
from pathlib import Path

from solvexa_leadgen.db import get_connection, initialize_database
from solvexa_leadgen.enrich.hunter import HunterClientProtocol
from solvexa_leadgen.enrich.site_contacts import SiteContactFinderProtocol
from solvexa_leadgen.models import TargetConfig
from solvexa_leadgen.sources.apollo import ApolloClientProtocol, Contact
from solvexa_leadgen.sources.google_places import Agency, PlacesClient


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def discover_agencies(
    targets: TargetConfig,
    places_client: PlacesClient,
) -> list[Agency]:
    """Search configured cities and terms, deduplicating by domain or place ID."""
    agencies: list[Agency] = []
    seen: set[str] = set()
    for city in targets.cities:
        for search_term in targets.search_terms:
            for agency in places_client.search(search_term, city):
                key = (
                    f"domain:{agency.domain}"
                    if agency.domain
                    else f"place:{agency.place_id}"
                )
                if key in seen:
                    continue
                seen.add(key)
                agencies.append(agency)
                if len(agencies) >= targets.daily_lead_limit:
                    return agencies
    return agencies


def save_discovered_agencies(
    agencies: list[Agency],
    database_path: Path | str | None = None,
) -> int:
    """Insert or refresh discovered agencies, enforcing domain/place de-duplication."""
    initialize_database(database_path)
    timestamp = _now()
    saved = 0
    connection = get_connection(database_path)
    try:
        with connection:
            for agency in agencies:
                existing = connection.execute(
                    """
                    SELECT id FROM leads
                    WHERE (? IS NOT NULL AND domain = ?)
                       OR (? <> '' AND place_id = ?)
                    ORDER BY id LIMIT 1
                    """,
                    (
                        agency.domain,
                        agency.domain,
                        agency.place_id,
                        agency.place_id,
                    ),
                ).fetchone()
                values = (
                    agency.company,
                    agency.website,
                    agency.domain,
                    agency.city,
                    agency.state,
                    agency.phone,
                    agency.address,
                    int(agency.recent_activity),
                    agency.place_id,
                    agency.source,
                    timestamp,
                    timestamp,
                    timestamp,
                )
                if existing:
                    connection.execute(
                        """
                        UPDATE leads SET company = ?, website = ?, domain = ?,
                            city = ?, state = ?, phone = ?, office_address = ?,
                            recent_activity = ?, place_id = ?, source = ?,
                            source_timestamp = ?, discovered_at = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (*values, existing["id"]),
                    )
                else:
                    connection.execute(
                        """
                        INSERT INTO leads
                            (company, website, domain, city, state, phone,
                             office_address, recent_activity, place_id, source,
                             source_timestamp, discovered_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        values,
                    )
                    saved += 1
                lead_id = (
                    existing["id"]
                    if existing
                    else connection.execute("SELECT last_insert_rowid()").fetchone()[0]
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'discovery', 'found', ?)
                    """,
                    (lead_id, agency.source),
                )
    finally:
        connection.close()
    return saved


def _choose_contact(
    apollo_contacts: list[Contact],
    site_contacts: list[Contact],
    hunter_contacts: list[Contact],
) -> tuple[Contact, str, str] | None:
    primary = next(
        (contact for contact in apollo_contacts if contact.first_name or contact.email),
        None,
    )
    if primary is None:
        primary = next(
            (
                contact
                for contact in site_contacts
                if contact.first_name or contact.email
            ),
            None,
        )
    if primary is None and hunter_contacts:
        primary = hunter_contacts[0]
    if primary is None:
        return None

    matching_email = next(
        (
            candidate
            for candidate in hunter_contacts
            if candidate.email
            and (
                not primary.first_name
                or candidate.first_name.casefold() == primary.first_name.casefold()
            )
            and (
                not primary.last_name
                or candidate.last_name.casefold() == primary.last_name.casefold()
            )
        ),
        None,
    )
    fallback_site = next(
        (
            contact
            for contact in site_contacts
            if contact.first_name.casefold() == primary.first_name.casefold()
            and contact.last_name.casefold() == primary.last_name.casefold()
        ),
        None,
    )
    email_source = primary.source if primary.email else ""
    linkedin_source = primary.source if primary.linkedin_url else ""
    email = primary.email
    if not email and matching_email:
        email = matching_email.email
        email_source = matching_email.source
    if not email and fallback_site and fallback_site.email:
        email = fallback_site.email
        email_source = fallback_site.source

    linkedin_url = primary.linkedin_url
    if not linkedin_url and fallback_site:
        linkedin_url = fallback_site.linkedin_url
        linkedin_source = fallback_site.source if linkedin_url else ""
    return (
        primary.model_copy(update={"email": email, "linkedin_url": linkedin_url}),
        email_source,
        linkedin_source,
    )


def enrich_agencies(
    apollo_client: ApolloClientProtocol,
    hunter_client: HunterClientProtocol,
    site_finder: SiteContactFinderProtocol,
    titles: list[str],
    database_path: Path | str | None = None,
) -> int:
    """Enrich discovered website leads and save decision-maker details."""
    initialize_database(database_path)
    connection = get_connection(database_path)
    enriched = 0
    timestamp = _now()
    try:
        leads = connection.execute(
            """
            SELECT id, domain, website FROM leads
            WHERE website <> '' AND domain IS NOT NULL AND domain <> ''
            ORDER BY id
            """
        ).fetchall()
        for lead in leads:
            apollo_contacts = apollo_client.find_decision_makers(lead["domain"], titles)
            site_contacts = site_finder.find_contacts(lead["website"])
            hunter_contacts = hunter_client.find_emails(lead["domain"])
            selected = _choose_contact(apollo_contacts, site_contacts, hunter_contacts)
            if selected is None:
                continue
            contact, email_source, linkedin_source = selected
            with connection:
                connection.execute(
                    """
                    UPDATE leads SET first_name = ?, last_name = ?, title = ?,
                        email = ?, linkedin_url = ?, contact_source = ?,
                        email_source = ?, linkedin_source = ?, enriched_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        contact.first_name,
                        contact.last_name,
                        contact.title,
                        contact.email or None,
                        contact.linkedin_url,
                        contact.source,
                        email_source,
                        linkedin_source,
                        timestamp,
                        timestamp,
                        lead["id"],
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_events (lead_id, stage, outcome, details)
                    VALUES (?, 'enrichment', 'contact_found', ?)
                    """,
                    (
                        lead["id"],
                        (
                            f"contact={contact.source};email={email_source};"
                            f"linkedin={linkedin_source}"
                        ),
                    ),
                )
            enriched += 1
    finally:
        connection.close()
    return enriched
