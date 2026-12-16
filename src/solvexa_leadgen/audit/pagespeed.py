"""Google PageSpeed Insights client and fixture-backed mock."""

from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from solvexa_leadgen.http_client import request_json


class MobilePerformance(BaseModel):
    """Mobile performance score returned by PageSpeed Insights."""

    score: int | None


class PageSpeedClient(Protocol):
    """Interface implemented by real and mock PageSpeed clients."""

    def analyze_mobile(self, website: str) -> MobilePerformance:
        """Return the mobile Lighthouse performance score for a website."""


class GooglePageSpeedClient:
    """Query Google's PageSpeed Insights API for mobile performance."""

    endpoint = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"

    def __init__(
        self,
        api_key: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=60)

    def analyze_mobile(self, website: str) -> MobilePerformance:
        params = {"url": website, "strategy": "mobile", "category": "performance"}
        if self.api_key:
            params["key"] = self.api_key
        payload = request_json(self.client, "GET", self.endpoint, params=params)
        lighthouse = payload.get("lighthouseResult", {})
        categories = (
            lighthouse.get("categories", {}) if isinstance(lighthouse, dict) else {}
        )
        performance = (
            categories.get("performance", {}) if isinstance(categories, dict) else {}
        )
        raw_score = performance.get("score") if isinstance(performance, dict) else None
        score = (
            round(float(raw_score) * 100)
            if isinstance(raw_score, (int, float))
            else None
        )
        if score is not None and not 0 <= score <= 100:
            raise ValueError(f"PageSpeed returned out-of-range score: {score}")
        return MobilePerformance(score=score)


class MockPageSpeedClient:
    """Return PageSpeed observations from test fixture data."""

    def __init__(self, fixture_path: Path) -> None:
        import json

        with fixture_path.open(encoding="utf-8") as file:
            self.scores: dict[str, int | None] = json.load(file)

    def analyze_mobile(self, website: str) -> MobilePerformance:
        hostname = urlsplit(
            website if "://" in website else f"https://{website}"
        ).hostname
        domain = (hostname or "").lower().removeprefix("www.")
        if domain not in self.scores:
            raise KeyError(f"No PageSpeed mock fixture for {domain or website}")
        return MobilePerformance(score=self.scores[domain])
