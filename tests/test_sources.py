import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from solvexa_leadgen.clients import build_lead_clients
from solvexa_leadgen.config import Settings
from solvexa_leadgen.enrich.hunter import HunterClient
from solvexa_leadgen.sources.apollo import ApolloClient
from solvexa_leadgen.sources.google_places import GooglePlacesClient, normalize_domain

FIXTURES = Path(__file__).parent / "fixtures"


def test_mock_clients_load_realistic_fixture_data() -> None:
    clients = build_lead_clients(Settings(_env_file=None, mock_apis=True), FIXTURES)

    agencies = clients.places.search("real estate agency", "Austin, TX")
    contacts = clients.apollo.find_decision_makers(
        "cedarhouserealty.com", ["Owner", "Broker"]
    )
    hunter_emails = clients.hunter.find_emails("cedarhouserealty.com")

    assert agencies[0].company == "Cedar House Realty"
    assert contacts[0].first_name == "Maya"
    assert hunter_emails[0].email == "maya@cedarhouserealty.com"


def test_google_places_maps_search_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Goog-Api-Key"] == "test-key"
        assert "places.websiteUri" in request.headers["X-Goog-FieldMask"]
        body = json.loads(request.content)
        assert body["textQuery"] == "real estate agency in Austin, TX"
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": "places/example",
                        "displayName": {"text": "Example Realty"},
                        "websiteUri": "https://www.example.com/about",
                        "formattedAddress": "100 Main St, Austin, TX 78701",
                        "rating": 4.5,
                        "userRatingCount": 17,
                    }
                ]
            },
        )

    client = GooglePlacesClient(
        "test-key", httpx.Client(transport=httpx.MockTransport(handler))
    )
    agencies = client.search("real estate agency", "Austin, TX")

    assert agencies[0].company == "Example Realty"
    assert agencies[0].domain == "example.com"
    assert agencies[0].city == "Austin"
    assert agencies[0].state == "TX"
    assert agencies[0].review_count == 17


def test_normalize_domain_handles_missing_scheme_and_invalid_input() -> None:
    assert normalize_domain("www.example.com/team") == "example.com"
    assert normalize_domain("") is None


def test_apollo_and_hunter_clients_map_provider_contacts() -> None:
    def apollo_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["q_organization_domains_list"] == ["example.com"]
        return httpx.Response(
            200,
            json={
                "people": [
                    {
                        "first_name": "Avery",
                        "last_name": "Reed",
                        "title": "Broker",
                        "email": "avery@example.com",
                        "linkedin_url": "https://www.linkedin.com/in/avery-reed",
                    }
                ]
            },
        )

    def hunter_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["domain"] == "example.com"
        return httpx.Response(
            200,
            json={
                "data": {
                    "emails": [
                        {
                            "first_name": "Avery",
                            "last_name": "Reed",
                            "position": "Broker",
                            "value": "avery@example.com",
                        }
                    ]
                }
            },
        )

    apollo = ApolloClient(
        "apollo-key", httpx.Client(transport=httpx.MockTransport(apollo_handler))
    )
    hunter = HunterClient(
        "hunter-key", httpx.Client(transport=httpx.MockTransport(hunter_handler))
    )

    apollo_contacts = apollo.find_decision_makers("example.com", ["Broker"])
    hunter_contacts = hunter.find_emails("example.com")

    assert apollo_contacts[0].linkedin_url.endswith("/avery-reed")
    assert apollo_contacts[0].source == "apollo"
    assert hunter_contacts[0].email == "avery@example.com"
    assert hunter_contacts[0].source == "hunter"


def test_google_places_marks_recent_review_activity() -> None:
    recent = (datetime.now(UTC) - timedelta(days=20)).isoformat()
    old = (datetime.now(UTC) - timedelta(days=120)).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": "places/recent",
                        "displayName": {"text": "Recent Realty"},
                        "reviews": [{"publishTime": recent}],
                    },
                    {
                        "id": "places/old",
                        "displayName": {"text": "Quiet Realty"},
                        "reviews": [{"publishTime": old}],
                    },
                ]
            },
        )

    client = GooglePlacesClient(
        "test-key", httpx.Client(transport=httpx.MockTransport(handler))
    )
    results = client.search("brokerage", "Austin, TX")

    assert results[0].recent_activity is True
    assert results[1].recent_activity is False
