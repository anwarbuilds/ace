"""Teamtailor career sites: ``https://<company>.teamtailor.com`` or a company's own domain (DIS-09, owner approved
2026-12-02).

Every Teamtailor career site publishes ``/jobs.rss``: each opening's title,
publication time, link, places, department and whole description, in one
request. robots.txt disallows only the application, messaging and internal-job
paths; Teamtailor's written terms are a contract with its customers and say
nothing against reading public job pages. FreeHire reads Teamtailor only
through a disguise, so ACE never asks FreeHire for it, and a refusal backs off
like any other.

The feed matched the jobs page exactly on every site tried (11 to 16
openings), but no large site could be checked, so a feed of ``FULL_FEED_GUARD``
openings or more is stored as a partial read: nothing is closed on it, in case
the feed stops at a limit.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from email.utils import parsedate_to_datetime
import html
import re
from typing import Any
import xml.etree.ElementTree as ElementTree

import httpx

from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import _flatten

SOURCE = "teamtailor"

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

TIMEOUT_SECONDS = 30.0

FULL_FEED_GUARD = 100

TT = "{https://teamtailor.com/locations}"

# Teamtailor's own hosts that are not a company's career site.
RESERVED = frozenset({"www", "app", "api", "cdn", "assets", "images", "support", "help", "status", "partner",
                      "marketplace", "docs", "developer", "blog"})

_HOST = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_POSTING_ID = re.compile(r"/jobs/(\d+)(?:-|/|$)")


def site_host(account: str) -> str:
    """A Teamtailor board is its career site's host."""

    value = (account or "").strip().strip("/").lower()
    value = re.sub(r"^https?://", "", value).split("/", 1)[0]
    if not _HOST.match(value):
        raise ValueError(f"A Teamtailor board is its career site's host; got {account!r}.")
    if value.endswith(".teamtailor.com") and value.removesuffix(".teamtailor.com") in RESERVED:
        raise ValueError(f"{value!r} is not a company's career site.")
    return value


def feed_url(account: str) -> str:
    return f"https://{site_host(account)}/jobs.rss"


def _text(element: ElementTree.Element | None) -> str:
    return " ".join((element.text or "").split()) if element is not None else ""


def parsed(feed: str) -> tuple[str | None, list[dict[str, Any]]]:
    """The site's own name and its openings, or ValueError when the answer is not a Teamtailor feed."""

    try:
        root = ElementTree.fromstring((feed or "").encode("utf-8"))
    except ElementTree.ParseError as error:
        raise ValueError("The answer is not a Teamtailor job feed.") from error
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("The answer is not a Teamtailor job feed.")
    rows = []
    for item in channel.findall("item"):
        link = _text(item.find("link"))
        places = []
        for place in item.findall(f"{TT}locations/{TT}location"):
            city, country = _text(place.find(f"{TT}city")), _text(place.find(f"{TT}country"))
            text = ", ".join(part for part in (city, country) if part) or _text(place.find(f"{TT}name"))
            if text:
                places.append(text)
        rows.append({
            "title": _text(item.find("title")),
            "link": link,
            "guid": _text(item.find("guid")),
            "published": _text(item.find("pubDate")),
            "remote": _text(item.find("remoteStatus")).lower(),
            "places": list(dict.fromkeys(places)),
            "department": _text(item.find(f"{TT}department")),
            "description": item.findtext("description") or "",
        })
    return (_text(channel.find("title")) or None), rows


def _posting_id(row: dict[str, Any]) -> str:
    found = _POSTING_ID.search(row.get("link") or "")
    return found.group(1) if found else (row.get("guid") or "")


def _published(value: str) -> datetime | None:
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


def _location(row: dict[str, Any]) -> str:
    text = "; ".join(row.get("places") or [])
    if row.get("remote") in ("fully", "remote", "fully_remote"):
        text = f"{text} (Remote)" if text else "Remote"
    return text


def job_of(company_name: str, row: dict[str, Any]) -> CanonicalJob | None:
    title = row.get("title") or ""
    posting = _posting_id(row)
    if not title or not posting or not row.get("link"):
        return None
    return CanonicalJob(
        source=SOURCE,
        company=company_name,
        external_id=posting,
        requisition_id=posting,
        title=title,
        location=_location(row),
        description=_flatten(html.unescape(row.get("description") or "")),
        official_url=row["link"],
        posted_at=_published(row.get("published") or ""),
    )


def fetch_teamtailor_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    client: httpx.Client | None = None,
) -> JobList:
    """Read every opening on one Teamtailor career site from its feed."""

    del should_fetch_detail
    owns = client is None
    http = client or httpx.Client(timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
    try:
        response = request_with_retry(lambda: http.get(feed_url(source_account)))
        response.raise_for_status()
        _name, rows = parsed(response.text)
    finally:
        if owns:
            http.close()
    jobs = [job for job in (job_of(company_name, row) for row in rows) if job is not None]
    return JobList(jobs, complete=len(rows) < FULL_FEED_GUARD)


def site_name(feed: str) -> str | None:
    """The name a career site's feed gives itself."""

    try:
        name, _rows = parsed(feed)
    except ValueError:
        return None
    return name if name and name.casefold() != "career site" else None


def board_rows(get_text: Callable[[str], str | None], account: str) -> list[dict]:
    """A site's openings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        _name, rows = parsed(get_text(feed_url(account)) or "")
    except ValueError:
        return []
    return [{"id": _posting_id(row), "title": row["title"], "url": row["link"], "location": _location(row)}
            for row in rows]


__all__ = ["FULL_FEED_GUARD", "SOURCE", "board_rows", "feed_url", "fetch_teamtailor_jobs", "parsed", "site_host",
           "site_name"]
