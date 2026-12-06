"""Shared pieces for boards that list first and describe each posting on its own page (DIS-09, Chat 10).

Each posting page of these platforms carries a schema.org JobPosting with the
whole description and the employer's name. A description is read only for a
title the gate could pass (``listed_details.descriptions``).
"""

from __future__ import annotations

from collections.abc import Callable
import html
import re

import httpx

from backend.app.adapters.retry import request_with_retry
from backend.app.adapters.sitemap_jobs import parse_posting_page
from backend.app.verification.employer_page import READ, UNREACHABLE, Reading, _flatten

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

TIMEOUT_SECONDS = 30.0

_TAGS = re.compile(r"<[^>]+>")


def plain(text: str | None) -> str:
    """Markup to one line of plain words."""

    return " ".join(html.unescape(_TAGS.sub(" ", text or "")).split())


def client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


def employer_of(markup: str) -> str | None:
    """The employer a posting page's own JobPosting names."""

    organization = (parse_posting_page(markup or "") or {}).get("hiringOrganization")
    name = organization.get("name") if isinstance(organization, dict) else None
    return plain(str(name)) or None if name else None


def jobposting_reader(http: httpx.Client) -> Callable[[str], Reading]:
    """Read one posting page's JobPosting description."""

    def read(url: str) -> Reading:
        try:
            response = request_with_retry(lambda: http.get(url))
        except httpx.HTTPError:
            return Reading(UNREACHABLE)
        if response.status_code != 200:
            return Reading(UNREACHABLE)
        posting = parse_posting_page(response.text) or {}
        text = _flatten(str(posting.get("description") or ""))
        return Reading(READ, text) if text else Reading(UNREACHABLE)

    return read


def page_title(markup: str) -> str:
    found = re.search(r"<title>(.*?)</title>", markup or "", re.IGNORECASE | re.DOTALL)
    return plain(found.group(1)) if found else ""


__all__ = ["USER_AGENT", "client", "employer_of", "jobposting_reader", "page_title", "plain"]
