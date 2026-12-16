"""ZeroBounce email verification API and fixture-backed mock."""

from pathlib import Path
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel

from solvexa_leadgen.http_client import request_json

VerificationStatus = Literal["valid", "invalid", "risky"]


class VerificationResult(BaseModel):
    """Normalized email verification result."""

    email: str
    status: VerificationStatus
    provider_status: str
    detail: str = ""
    source: str


class EmailVerifier(Protocol):
    """Interface implemented by real and mock email verifiers."""

    def verify(self, email: str) -> VerificationResult:
        """Check deliverability of one email address."""


def _normalize_status(status: str, sub_status: str = "") -> VerificationStatus:
    normalized_status = status.casefold().strip()
    normalized_sub_status = sub_status.casefold().strip()
    if normalized_status == "valid" and normalized_sub_status not in {
        "disposable",
        "toxic",
        "role_based_catch_all",
    }:
        return "valid"
    if normalized_sub_status in {"disposable", "toxic", "role_based_catch_all"}:
        return "invalid"
    if normalized_status in {"invalid", "do_not_mail", "abuse", "spamtrap"}:
        return "invalid"
    return "risky"


class ZeroBounceClient:
    """Validate addresses through ZeroBounce's official validation endpoint."""

    endpoint = "https://api.zerobounce.net/v2/validate"

    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=20)

    def verify(self, email: str) -> VerificationResult:
        if not email.strip():
            return VerificationResult(
                email=email,
                status="invalid",
                provider_status="missing",
                detail="No email address was supplied",
                source="zerobounce",
            )
        normalized_email = email.strip().lower()
        payload = request_json(
            self.client,
            "GET",
            self.endpoint,
            params={"api_key": self.api_key, "email": normalized_email},
        )
        provider_status = str(payload.get("status", "unknown"))
        sub_status = str(payload.get("sub_status", "") or "")
        return VerificationResult(
            email=normalized_email,
            status=_normalize_status(provider_status, sub_status),
            provider_status=provider_status,
            detail=sub_status,
            source="zerobounce",
        )


class MockEmailVerifier:
    """Return realistic deterministic verification outcomes from test fixtures."""

    def __init__(self, fixture_path: Path) -> None:
        import json

        with fixture_path.open(encoding="utf-8") as file:
            self.results: dict[str, dict[str, str]] = json.load(file)

    def verify(self, email: str) -> VerificationResult:
        normalized_email = email.strip().lower()
        if not normalized_email:
            return VerificationResult(
                email="",
                status="invalid",
                provider_status="missing",
                detail="No email address was supplied",
                source="mock",
            )
        result = self.results.get(
            normalized_email,
            {"status": "unknown", "sub_status": "not_in_fixture"},
        )
        provider_status = result.get("status", "unknown")
        sub_status = result.get("sub_status", "")
        return VerificationResult(
            email=normalized_email,
            status=_normalize_status(provider_status, sub_status),
            provider_status=provider_status,
            detail=sub_status,
            source="mock",
        )
