"""Apollo people-search API and fixture-backed mock."""

from pathlib import Path
from typing import Protocol

import httpx
from pydantic import BaseModel

from solvexa_leadgen.http_client import request_json


class Contact(BaseModel):
    """A decision-maker contact candidate associated with an agency."""

    first_name: str = ""
    last_name: str = ""
    title: str = ""
    email: str = ""
    linkedin_url: str = ""
    source: str


class ApolloClientProtocol(Protocol):
    """Interface implemented by real and mock Apollo clients."""

    def find_decision_makers(self, domain: str, titles: list[str]) -> list[Contact]:
        """Find decision makers associated with a company domain."""


class ApolloClient:
    """Query Apollo's official people-search API by organization domain."""

    endpoint = "https://api.apollo.io/api/v1/mixed_people/api_search"

    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=20)

    def find_decision_makers(self, domain: str, titles: list[str]) -> list[Contact]:
        payload = request_json(
            self.client,
            "POST",
            self.endpoint,
            headers={"Content-Type": "application/json", "Cache-Control": "no-cache"},
            json={
                "api_key": self.api_key,
                "q_organization_domains_list": [domain],
                "person_titles": titles,
                "page": 1,
                "per_page": 10,
            },
        )
        people = payload.get("people", [])
        if not isinstance(people, list):
            return []
        return [
            Contact(
                first_name=str(person.get("first_name") or ""),
                last_name=str(person.get("last_name") or ""),
                title=str(person.get("title") or ""),
                email=str(person.get("email") or ""),
                linkedin_url=str(person.get("linkedin_url") or ""),
                source="apollo",
            )
            for person in people
            if isinstance(person, dict)
        ]


class MockApolloClient:
    """Return Apollo-style contacts from a fixture keyed by domain."""

    def __init__(self, fixture_path: Path) -> None:
        import json

        with fixture_path.open(encoding="utf-8") as file:
            self.contacts: dict[str, list[Contact]] = json.load(file)

    def find_decision_makers(self, domain: str, titles: list[str]) -> list[Contact]:
        candidates = [
            Contact.model_validate(contact) for contact in self.contacts.get(domain, [])
        ]
        title_set = {title.casefold() for title in titles}
        return [
            contact
            for contact in candidates
            if not contact.title or contact.title.casefold() in title_set
        ]
