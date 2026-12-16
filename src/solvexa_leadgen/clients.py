"""Construct API clients from validated runtime settings."""

from dataclasses import dataclass
from pathlib import Path

from solvexa_leadgen.audit.pagespeed import (
    GooglePageSpeedClient,
    MockPageSpeedClient,
    PageSpeedClient,
)
from solvexa_leadgen.audit.site_checks import (
    HTMLPageFetcher,
    MockHTMLPageFetcher,
    RobotsAwareHTMLFetcher,
    WebsiteAuditor,
)
from solvexa_leadgen.config import Settings
from solvexa_leadgen.enrich.hunter import (
    HunterClient,
    HunterClientProtocol,
    MockHunterClient,
)
from solvexa_leadgen.enrich.site_contacts import (
    MockSiteContactFinder,
    SiteContactFinder,
    SiteContactFinderProtocol,
)
from solvexa_leadgen.personalize import (
    ClaudePersonalizationClient,
    MockClaudeClient,
    PersonalizationClient,
)
from solvexa_leadgen.sources.apollo import (
    ApolloClient,
    ApolloClientProtocol,
    MockApolloClient,
)
from solvexa_leadgen.sources.google_places import (
    GooglePlacesClient,
    MockGooglePlacesClient,
    PlacesClient,
)
from solvexa_leadgen.verify.email_verify import (
    EmailVerifier,
    MockEmailVerifier,
    ZeroBounceClient,
)


@dataclass(frozen=True)
class LeadClients:
    """Discovery and enrichment clients selected for the runtime mode."""

    places: PlacesClient
    apollo: ApolloClientProtocol
    hunter: HunterClientProtocol
    site_contacts: SiteContactFinderProtocol


@dataclass(frozen=True)
class ProcessingClients:
    """Verification and website-audit clients selected for runtime mode."""

    verifier: EmailVerifier
    pagespeed: PageSpeedClient
    page_fetcher: HTMLPageFetcher
    auditor: WebsiteAuditor


def _fixture_directory(fixture_dir: Path | None = None) -> Path:
    resolved = fixture_dir or Path.cwd() / "tests" / "fixtures"
    if not resolved.is_dir():
        resolved = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
    return resolved


def build_personalization_client(
    settings: Settings,
    fixture_path: Path | None = None,
) -> PersonalizationClient:
    """Build the configured Claude client or its deterministic fixture mock."""
    if settings.mock_apis:
        return MockClaudeClient(
            fixture_path or _fixture_directory() / "personalization.json"
        )
    if settings.anthropic_api_key is None:
        raise ValueError("Missing API key setting for Anthropic")
    if not settings.anthropic_model:
        raise ValueError("ANTHROPIC_MODEL must be configured")
    return ClaudePersonalizationClient(
        settings.anthropic_api_key.get_secret_value(),
        settings.anthropic_model,
    )


def build_lead_clients(
    settings: Settings,
    fixture_dir: Path | None = None,
) -> LeadClients:
    """Build fixture-backed mocks or authenticated API clients."""
    if settings.mock_apis:
        resolved_fixtures = _fixture_directory(fixture_dir)
        return LeadClients(
            places=MockGooglePlacesClient(resolved_fixtures / "google_places.json"),
            apollo=MockApolloClient(resolved_fixtures / "apollo.json"),
            hunter=MockHunterClient(resolved_fixtures / "hunter.json"),
            site_contacts=MockSiteContactFinder(
                resolved_fixtures / "website_contacts.json"
            ),
        )

    required_keys = {
        "Google Places": settings.google_places_api_key,
        "Apollo": settings.apollo_api_key,
        "Hunter": settings.hunter_api_key,
    }
    missing = [name for name, key in required_keys.items() if key is None]
    if missing:
        raise ValueError(f"Missing API key settings for: {', '.join(missing)}")
    return LeadClients(
        places=GooglePlacesClient(settings.google_places_api_key.get_secret_value()),
        apollo=ApolloClient(settings.apollo_api_key.get_secret_value()),
        hunter=HunterClient(settings.hunter_api_key.get_secret_value()),
        site_contacts=SiteContactFinder(),
    )


def build_email_verifier(
    settings: Settings,
    fixture_dir: Path | None = None,
) -> EmailVerifier:
    """Build only the configured email verifier."""
    if settings.mock_apis:
        return MockEmailVerifier(
            _fixture_directory(fixture_dir) / "email_verification.json"
        )
    if settings.zerobounce_api_key is None:
        raise ValueError("Missing API key setting for ZeroBounce")
    return ZeroBounceClient(settings.zerobounce_api_key.get_secret_value())


def build_website_auditor(
    settings: Settings,
    fixture_dir: Path | None = None,
) -> WebsiteAuditor:
    """Build only the configured website auditor."""
    if settings.mock_apis:
        resolved_fixtures = _fixture_directory(fixture_dir)
        pagespeed: PageSpeedClient = MockPageSpeedClient(
            resolved_fixtures / "pagespeed.json"
        )
        page_fetcher: HTMLPageFetcher = MockHTMLPageFetcher(
            resolved_fixtures / "website_html.json"
        )
    else:
        pagespeed = GooglePageSpeedClient(
            settings.pagespeed_api_key.get_secret_value()
            if settings.pagespeed_api_key
            else None
        )
        page_fetcher = RobotsAwareHTMLFetcher()
    return WebsiteAuditor(pagespeed, page_fetcher)


def build_processing_clients(
    settings: Settings,
    fixture_dir: Path | None = None,
) -> ProcessingClients:
    """Build email-verification and audit clients for mock or live operation."""
    verifier = build_email_verifier(settings, fixture_dir)
    auditor = build_website_auditor(settings, fixture_dir)
    return ProcessingClients(
        verifier=verifier,
        pagespeed=auditor.pagespeed,
        page_fetcher=auditor.page_fetcher,
        auditor=auditor,
    )
