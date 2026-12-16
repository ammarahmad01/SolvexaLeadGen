"""Robots-aware decision-maker discovery from agency-owned web pages."""

import re
import time
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from solvexa_leadgen.sources.apollo import Contact

USER_AGENT = "SolvexaLeadGenBot/1.0 (contact: info.solvexa@gmail.com)"
TITLE_PATTERN = re.compile(
    r"\b(?:Managing Broker|Broker|Owner|Founder|Team Lead)\b", re.IGNORECASE
)
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
LINKEDIN_HOSTS = {"linkedin.com", "www.linkedin.com"}


class SiteContactFinderProtocol(Protocol):
    """Interface for real and fixture-backed website contact discovery."""

    def find_contacts(self, website: str) -> list[Contact]:
        """Find contact details on the agency's own website."""


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.text: list[str] = []
        self._active_anchor: str | None = None
        self._anchor_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        attributes = dict(attrs)
        self._active_anchor = attributes.get("href")
        self._anchor_text = []

    def handle_data(self, data: str) -> None:
        cleaned = data.strip()
        if cleaned:
            self.text.append(cleaned)
        if self._active_anchor and cleaned:
            self._anchor_text.append(cleaned)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._active_anchor:
            self.links.append((self._active_anchor, " ".join(self._anchor_text)))
            self._active_anchor = None
            self._anchor_text = []


def _is_same_origin(base_url: str, candidate_url: str) -> bool:
    base = urlsplit(base_url)
    candidate = urlsplit(candidate_url)
    return (
        candidate.scheme == base.scheme
        and candidate.hostname == base.hostname
        and candidate.port == base.port
    )


def _contact_from_lines(
    lines: list[str], emails: list[str], linkedin_url: str
) -> list[Contact]:
    contacts: list[Contact] = []
    seen: set[tuple[str, str]] = set()
    for index, line in enumerate(lines):
        title_match = TITLE_PATTERN.search(line)
        if not title_match:
            continue
        before_title = line[: title_match.start()].strip(" ,|:-\u2013\u2014")
        name_match = re.search(
            r"\b([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?"
            r"(?:\s+[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?){1,2})\b",
            before_title,
        )
        if not name_match and index > 0:
            name_match = re.search(
                r"\b([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?"
                r"(?:\s+[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?){1,2})\b",
                lines[index - 1],
            )
        if not name_match:
            continue
        full_name = name_match.group(1).split()
        key = (full_name[0].casefold(), full_name[-1].casefold())
        if key in seen:
            continue
        seen.add(key)
        line_emails = EMAIL_PATTERN.findall(line)
        email = line_emails[0] if line_emails else ""
        contacts.append(
            Contact(
                first_name=full_name[0],
                last_name=full_name[-1],
                title=title_match.group(0),
                email=email,
                linkedin_url=linkedin_url,
                source="website",
            )
        )
    if contacts or not emails:
        return contacts
    return [Contact(email=emails[0], linkedin_url=linkedin_url, source="website")]


class SiteContactFinder:
    """Fetch only robots-permitted pages on the agency's own origin."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        minimum_interval: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client or httpx.Client(
            timeout=15,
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

    def find_contacts(self, website: str) -> list[Contact]:
        root_url = website if "://" in website else f"https://{website}"
        parsed_root = urlsplit(root_url)
        host = parsed_root.hostname
        if not host or parsed_root.scheme not in {"http", "https"}:
            return []
        robots_url = urljoin(root_url, "/robots.txt")
        robots_response = self._get(robots_url, host)
        robots = RobotFileParser()
        robots.set_url(robots_url)
        robots.parse(robots_response.text.splitlines())
        user_agent = USER_AGENT.split("/", 1)[0]
        if not robots.can_fetch(user_agent, root_url):
            return []

        home_response = self._get(root_url, host)
        home_parser = _PageParser()
        home_parser.feed(home_response.text)
        page_urls = [root_url]
        for href, label in home_parser.links:
            candidate = urljoin(root_url, href)
            text = f"{href} {label}".casefold()
            if _is_same_origin(root_url, candidate) and any(
                word in text for word in ("about", "team", "leadership", "people")
            ):
                page_urls.append(candidate)
        for path in ("/about", "/team"):
            candidate = urljoin(root_url, path)
            if robots.can_fetch(user_agent, candidate):
                page_urls.append(candidate)

        permitted_urls = list(
            dict.fromkeys(
                url
                for url in page_urls
                if _is_same_origin(root_url, url) and robots.can_fetch(user_agent, url)
            )
        )
        linkedin_url = next(
            (
                urljoin(root_url, href)
                for href, _ in home_parser.links
                if urlsplit(urljoin(root_url, href)).hostname in LINKEDIN_HOSTS
            ),
            "",
        )
        contacts: list[Contact] = []
        for page_url in permitted_urls:
            response = (
                home_response if page_url == root_url else self._get(page_url, host)
            )
            parser = _PageParser()
            parser.feed(response.text)
            if not linkedin_url:
                linkedin_url = next(
                    (
                        urljoin(root_url, href)
                        for href, _ in parser.links
                        if urlsplit(urljoin(root_url, href)).hostname in LINKEDIN_HOSTS
                    ),
                    "",
                )
            lines = parser.text
            emails = list(dict.fromkeys(EMAIL_PATTERN.findall(response.text)))
            contacts.extend(_contact_from_lines(lines, emails, linkedin_url))
        if linkedin_url:
            contacts = [
                contact.model_copy(
                    update={"linkedin_url": contact.linkedin_url or linkedin_url}
                )
                for contact in contacts
            ]
        return contacts


class MockSiteContactFinder:
    """Load agency-owned website contact observations from test fixtures."""

    def __init__(self, fixture_path: Path) -> None:
        import json

        with fixture_path.open(encoding="utf-8") as file:
            self.contacts: dict[str, list[Contact]] = json.load(file)

    def find_contacts(self, website: str) -> list[Contact]:
        from solvexa_leadgen.sources.google_places import normalize_domain

        domain = normalize_domain(website)
        return [
            Contact.model_validate(contact)
            for contact in self.contacts.get(domain or "", [])
        ]
