"""Google Places discovery API and its fixture-backed mock."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import BaseModel

from solvexa_leadgen.http_client import request_json


class Agency(BaseModel):
    """A real estate agency returned by a discovery source."""

    place_id: str
    company: str
    website: str = ""
    domain: str | None = None
    address: str = ""
    city: str = ""
    state: str = ""
    phone: str = ""
    rating: float | None = None
    review_count: int = 0
    recent_activity: bool = False
    source: str = "google_places"


class PlacesClient(Protocol):
    """Interface implemented by real and mock discovery clients."""

    def search(self, query: str, city: str) -> list[Agency]:
        """Find agencies matching a search term in a city."""


def normalize_domain(website: str) -> str | None:
    """Return a normalized host name from a website URL."""
    from urllib.parse import urlsplit

    candidate = website.strip()
    if not candidate:
        return None
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    hostname = urlsplit(candidate).hostname
    if not hostname:
        return None
    normalized = hostname.lower().rstrip(".")
    return normalized[4:] if normalized.startswith("www.") else normalized


def _agency_from_place(place: dict[str, object], city: str) -> Agency | None:
    display_name = place.get("displayName")
    name = display_name.get("text") if isinstance(display_name, dict) else None
    if not name or not place.get("id"):
        return None
    website = str(place.get("websiteUri", "") or "")
    address = str(place.get("formattedAddress", "") or "")
    cutoff = datetime.now(UTC) - timedelta(days=90)
    reviews = place.get("reviews", [])
    recent_activity = False
    if isinstance(reviews, list):
        for review in reviews:
            if not isinstance(review, dict):
                continue
            publish_time = review.get("publishTime")
            if not isinstance(publish_time, str):
                continue
            try:
                published = datetime.fromisoformat(publish_time.replace("Z", "+00:00"))
            except ValueError:
                continue
            if published.tzinfo is None:
                published = published.replace(tzinfo=UTC)
            if published >= cutoff:
                recent_activity = True
                break
    city_parts = [part.strip() for part in city.split(",")]
    return Agency(
        place_id=str(place["id"]),
        company=str(name),
        website=website,
        domain=normalize_domain(website),
        address=address,
        city=city_parts[0],
        state=city_parts[1] if len(city_parts) > 1 else "",
        phone=str(place.get("nationalPhoneNumber", "") or ""),
        rating=(
            place.get("rating")
            if isinstance(place.get("rating"), (int, float))
            else None
        ),
        review_count=int(place.get("userRatingCount", 0) or 0),
        recent_activity=recent_activity,
    )


class GooglePlacesClient:
    """Search the official Google Places API (New) text-search endpoint."""

    endpoint = "https://places.googleapis.com/v1/places:searchText"

    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=20)

    def search(self, query: str, city: str) -> list[Agency]:
        payload = request_json(
            self.client,
            "POST",
            self.endpoint,
            headers={
                "X-Goog-Api-Key": self.api_key,
                "X-Goog-FieldMask": (
                    "places.id,places.displayName,places.formattedAddress,"
                    "places.websiteUri,places.nationalPhoneNumber,places.rating,"
                    "places.userRatingCount,places.reviews"
                ),
            },
            json={"textQuery": f"{query} in {city}", "pageSize": 20},
        )
        places = payload.get("places", [])
        if not isinstance(places, list):
            return []
        agencies = [
            agency
            for place in places
            if isinstance(place, dict)
            and (agency := _agency_from_place(place, city)) is not None
        ]
        return agencies


class MockGooglePlacesClient:
    """Return realistic agency records from the test fixture collection."""

    def __init__(self, fixture_path: Path) -> None:
        import json

        with fixture_path.open(encoding="utf-8") as file:
            data = json.load(file)
        self.agencies = [Agency.model_validate(item) for item in data]

    def search(self, query: str, city: str) -> list[Agency]:
        normalized_city = city.split(",", maxsplit=1)[0].strip().casefold()
        return [
            agency
            for agency in self.agencies
            if agency.city.casefold() == normalized_city
        ]
