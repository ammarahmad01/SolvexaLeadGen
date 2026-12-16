"""Robots-aware website fetching and evidence-based site audit checks."""

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from pydantic import BaseModel

from solvexa_leadgen.audit.pagespeed import PageSpeedClient
from solvexa_leadgen.enrich.site_contacts import USER_AGENT

CHAT_MARKERS = (
    "tidio",
    "intercom",
    "drift",
    "livechat",
    "tawk.to",
    "crisp.chat",
    "zendesk",
)
BOOKING_MARKERS = (
    "calendly",
    "acuity",
    "showingtime",
    "setmore",
    "appointment",
    "booking",
)
TRACKING_MARKERS = (
    "hubspot",
    "salesforce",
    "zoho",
    "marketo",
    "activecampaign",
    "googletagmanager",
    "google-analytics",
    "gtag(",
    "fbq(",
)
CMS_MARKERS = {
    "WordPress": ("wp-content", "wordpress"),
    "Wix": ("wix.com", "wixstatic.com"),
    "Squarespace": ("squarespace",),
    "Webflow": ("webflow",),
    "GoDaddy": ("godaddy",),
}
COPYRIGHT_YEAR_PATTERN = re.compile(
    r"(?:©|&copy;|copyright)\s*(\d{4}(?:\s*[-–]\s*\d{4})?)", re.I
)
VIEWPORT_PATTERN = re.compile(r"<meta\b[^>]*\bname\s*=\s*['\"]viewport['\"]", re.I)
FORM_PATTERN = re.compile(r"<form\b", re.I)


class FetchedPage(BaseModel):
    """HTML content fetched from a robots-permitted website page."""

    url: str
    html: str


class HTMLPageFetcher(Protocol):
    """Interface implemented by real and fixture-backed HTML fetchers."""

    def fetch_homepage(self, website: str) -> FetchedPage | None:
        """Fetch the homepage if robots.txt permits it."""


class RobotsAwareHTMLFetcher:
    """Fetch a single homepage after checking robots.txt and applying a delay."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        minimum_interval: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client or httpx.Client(
            timeout=20,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
        self.minimum_interval = minimum_interval
        self.sleep = sleep
        self._last_request_at: dict[str, float] = {}

    def _get(self, url: str, host: str) -> httpx.Response:
        elapsed = time.monotonic() - self._last_request_at.get(host, 0)
        if elapsed < self.minimum_interval:
            self.sleep(self.minimum_interval - elapsed)
        response = self.client.get(url)
        self._last_request_at[host] = time.monotonic()
        response.raise_for_status()
        return response

    def fetch_homepage(self, website: str) -> FetchedPage | None:
        homepage = website if "://" in website else f"https://{website}"
        parsed = urlsplit(homepage)
        host = parsed.hostname
        if not host or parsed.scheme not in {"http", "https"}:
            return None
        robots_url = urljoin(homepage, "/robots.txt")
        robots_response = self._get(robots_url, host)
        robots = RobotFileParser()
        robots.set_url(robots_url)
        robots.parse(robots_response.text.splitlines())
        bot_name = USER_AGENT.split("/", 1)[0]
        if not robots.can_fetch(bot_name, homepage):
            return None
        response = self._get(homepage, host)
        return FetchedPage(url=str(response.url), html=response.text)


class MockHTMLPageFetcher:
    """Load homepage HTML observations from test fixtures."""

    def __init__(self, fixture_path: Path) -> None:
        import json

        with fixture_path.open(encoding="utf-8") as file:
            self.pages: dict[str, str] = json.load(file)

    def fetch_homepage(self, website: str) -> FetchedPage | None:
        hostname = urlsplit(
            website if "://" in website else f"https://{website}"
        ).hostname
        domain = (hostname or "").lower().removeprefix("www.")
        if domain not in self.pages:
            raise KeyError(f"No website HTML mock fixture for {domain or website}")
        return FetchedPage(
            url=website if "://" in website else f"https://{website}",
            html=self.pages[domain],
        )


class AuditFinding(BaseModel):
    """One observed website signal, with an optional scoring trigger."""

    check_name: str
    observed: bool
    value: str = ""
    details: str = ""
    trigger: bool = False


class WebsiteAudit(BaseModel):
    """Collected website evidence and scoring triggers for one lead."""

    pagespeed_mobile: int | None = None
    findings: list[AuditFinding]
    triggers: list[str]
    problem_summary: str


class WebsiteAuditor:
    """Evaluate measurable site signals without treating them as proof."""

    def __init__(
        self,
        pagespeed: PageSpeedClient,
        page_fetcher: HTMLPageFetcher,
        current_year: int | None = None,
        slow_mobile_threshold: int = 50,
    ) -> None:
        if not 0 <= slow_mobile_threshold <= 100:
            raise ValueError("slow_mobile_threshold must be between 0 and 100")
        self.pagespeed = pagespeed
        self.page_fetcher = page_fetcher
        self.current_year = current_year or datetime.now(UTC).year
        self.slow_mobile_threshold = slow_mobile_threshold

    def audit(self, website: str) -> WebsiteAudit:
        """Audit a website and return only signals supported by collected evidence."""
        page = self.page_fetcher.fetch_homepage(website)
        if page is None:
            requested_url = website if "://" in website else f"https://{website}"
            no_https = urlsplit(requested_url).scheme != "https"
            findings = [
                AuditFinding(
                    check_name="no_https",
                    observed=no_https,
                    value="http" if no_https else "https",
                    details="Homepage was blocked by robots.txt",
                    trigger=no_https,
                )
            ]
            return self._result(None, findings)

        html = page.html
        lowered_html = html.casefold()
        mobile = self.pagespeed.analyze_mobile(page.url).score
        no_https = urlsplit(page.url).scheme != "https"
        no_viewport = VIEWPORT_PATTERN.search(html) is None
        has_chat = any(marker in lowered_html for marker in CHAT_MARKERS)
        has_booking = any(marker in lowered_html for marker in BOOKING_MARKERS)
        has_tracking = any(marker in lowered_html for marker in TRACKING_MARKERS)
        has_form = FORM_PATTERN.search(html) is not None
        cms = next(
            (
                name
                for name, markers in CMS_MARKERS.items()
                if any(marker in lowered_html for marker in markers)
            ),
            "",
        )
        copyright_years = [
            int(re.search(r"\d{4}", match.group(1)).group(0))
            for match in COPYRIGHT_YEAR_PATTERN.finditer(lowered_html)
        ]
        outdated_copyright = bool(copyright_years) and max(copyright_years) < (
            self.current_year
        )
        findings = [
            AuditFinding(
                check_name="slow_mobile",
                observed=mobile is not None and mobile < self.slow_mobile_threshold,
                value="" if mobile is None else str(mobile),
                details=f"Mobile performance threshold is {self.slow_mobile_threshold}",
                trigger=mobile is not None and mobile < self.slow_mobile_threshold,
            ),
            AuditFinding(
                check_name="no_https",
                observed=no_https,
                value=urlsplit(page.url).scheme,
                trigger=no_https,
            ),
            AuditFinding(
                check_name="no_mobile_viewport",
                observed=no_viewport,
                trigger=no_viewport,
            ),
            AuditFinding(
                check_name="no_chat",
                observed=not has_chat,
                trigger=not has_chat,
            ),
            AuditFinding(
                check_name="no_booking",
                observed=not has_booking,
                trigger=not has_booking,
            ),
            AuditFinding(
                check_name="outdated_copyright",
                observed=outdated_copyright,
                value=str(max(copyright_years)) if copyright_years else "",
                trigger=outdated_copyright,
            ),
            AuditFinding(check_name="cms", observed=bool(cms), value=cms),
            AuditFinding(
                check_name="no_crm_tracking",
                observed=not has_tracking,
                trigger=not has_tracking,
            ),
            AuditFinding(
                check_name="contact_form_only",
                observed=has_form
                and not has_chat
                and not has_booking
                and not has_tracking,
                trigger=has_form
                and not has_chat
                and not has_booking
                and not has_tracking,
            ),
        ]
        return self._result(mobile, findings)

    @staticmethod
    def _result(
        pagespeed_mobile: int | None,
        findings: list[AuditFinding],
    ) -> WebsiteAudit:
        triggers = [finding.check_name for finding in findings if finding.trigger]
        summaries = [
            f"{finding.check_name} ({finding.value})"
            if finding.value
            else finding.check_name
            for finding in findings
            if finding.trigger
        ]
        return WebsiteAudit(
            pagespeed_mobile=pagespeed_mobile,
            findings=findings,
            triggers=triggers,
            problem_summary=", ".join(summaries),
        )
