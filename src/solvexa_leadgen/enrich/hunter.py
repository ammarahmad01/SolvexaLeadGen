"""Hunter domain-search API and fixture-backed mock."""

from pathlib import Path
from typing import Protocol

import httpx

from solvexa_leadgen.http_client import request_json
from solvexa_leadgen.sources.apollo import Contact


class HunterClientProtocol(Protocol):
    """Interface implemented by real and mock Hunter clients."""

    def find_emails(self, domain: str) -> list[Contact]:
        """Find publicly sourced email candidates for a company domain."""


class HunterClient:
    """Search Hunter's official Domain Search endpoint."""

    endpoint = "https://api.hunter.io/v2/domain-search"

    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=20)

    def find_emails(self, domain: str) -> list[Contact]:
        payload = request_json(
            self.client,
            "GET",
            self.endpoint,
            params={"domain": domain, "api_key": self.api_key},
        )
        data = payload.get("data", {})
        emails = data.get("emails", []) if isinstance(data, dict) else []
        if not isinstance(emails, list):
            return []
        return [
            Contact(
                first_name=str(person.get("first_name") or ""),
                last_name=str(person.get("last_name") or ""),
                title=str(person.get("position") or ""),
                email=str(person.get("value") or ""),
                linkedin_url="",
                source="hunter",
            )
            for person in emails
            if isinstance(person, dict) and person.get("value")
        ]


class MockHunterClient:
    """Return verified fixture email candidates for known domains."""

    def __init__(self, fixture_path: Path) -> None:
        import json

        with fixture_path.open(encoding="utf-8") as file:
            self.contacts: dict[str, list[Contact]] = json.load(file)

    def find_emails(self, domain: str) -> list[Contact]:
        return [
            Contact.model_validate(contact) for contact in self.contacts.get(domain, [])
        ]
