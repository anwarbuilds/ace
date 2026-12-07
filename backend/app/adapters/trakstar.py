"""Trakstar Hire boards: ``https://<company>.hire.trakstar.com`` (DIS-09, owner approved 2026-12-06).

Every board publishes its open positions as one RSS feed,
``/jobfeeds/<company>``: each posting's title, link, whole description,
place and type, in one request. robots.txt allows the board and its postings
(only ``/prepare`` and an older list are disallowed); Trakstar's terms bind
its clients and say nothing against reading public job pages. The feed's
dates are whole days in another time zone, so they are not used.
"""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Any
from xml.etree import ElementTree

import httpx

from backend.app.adapters.posting_pages import client as new_client, plain
from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import _flatten

SOURCE = "trakstar"

RESERVED = frozenset({"www", "app", "api", "help", "support", "status", "cdn", "assets", "hire"})

FULL_FEED_GUARD = 1000

EMPLOYMENT_TYPES = {
    "full_time": "full-time",
    "part_time": "part-time",
    "contract": "contract",
    "contractor": "contract",
    "temporary": "contract",
    "internship": "internship",
    "intern": "internship",
}

_ACCOUNT = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_JOB_NS = "{https://recruiterbox.com/rss/job/}"
_POSTING = re.compile(r"^https?://([a-z0-9-]+)\.hire\.trakstar\.com/jobs/([A-Za-z0-9]{4,20})/?$", re.IGNORECASE)
_META = re.compile(r"<h2\s+id=[\"']job_meta[\"'][^>]*>.*?</h2>", re.IGNORECASE | re.DOTALL)
_JOBS_AT = re.compile(r"^\s*jobs\s+at\s+(.+?)\s*$", re.IGNORECASE)


def board_account(account: str) -> str:
    value = (account or "").strip().lower()
    if not _ACCOUNT.match(value) or value in RESERVED:
        raise ValueError(f"A Trakstar Hire account is the board's subdomain on hire.trakstar.com; got {account!r}.")
    return value


def board_url(account: str) -> str:
    return f"https://{board_account(account)}.hire.trakstar.com/"


def feed_url(account: str) -> str:
    account = board_account(account)
    return f"https://{account}.hire.trakstar.com/jobfeeds/{account}"


def _channel(markup: str):
    try:
        root = ElementTree.fromstring((markup or "").lstrip().encode("utf-8"))
    except ElementTree.ParseError as error:
        raise ValueError("The answer is not a Trakstar job feed.") from error
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("The answer is not a Trakstar job feed.")
    return channel


def _place(item) -> str:
    parts = []
    for field in ("locationCity", "locationState", "locationCountry"):
        value = plain(item.findtext(_JOB_NS + field) or "")
        if value and value.lower() != "none" and value not in parts:
            parts.append(value)
    return ", ".join(parts)


def listed(account: str, markup: str) -> list[dict[str, str]]:
    """The postings a board's feed holds: id, link, title, place, type and description."""

    account = board_account(account)
    rows: dict[str, dict[str, str]] = {}
    for item in _channel(markup).findall("item"):
        link = (item.findtext("link") or item.findtext("guid") or "").strip()
        found = _POSTING.match(link)
        title = plain(item.findtext("title") or "")
        # Only postings on this board: a feed never speaks for another.
        if not found or found.group(1).lower() != account or not title:
            continue
        number = found.group(2)
        kind = (item.findtext(_JOB_NS + "positionType") or "").strip().lower()
        rows.setdefault(number, {
            "id": number,
            "url": f"https://{account}.hire.trakstar.com/jobs/{number}/",
            "title": title,
            "location": _place(item),
            "employment_type": EMPLOYMENT_TYPES.get(kind, ""),
            "description": _flatten(_META.sub(" ", item.findtext("description") or "")),
        })
    return list(rows.values())


def board_name(markup: str) -> str | None:
    """The company a feed names: "Jobs at <Company>"."""

    try:
        title = plain(_channel(markup).findtext("title") or "")
    except ValueError:
        return None
    found = _JOBS_AT.match(title)
    return found.group(1) if found else None


def fetch_trakstar_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    client: httpx.Client | None = None,
    **_unused: Any,
) -> list[CanonicalJob]:
    """Read every posting on one Trakstar Hire board from its feed."""

    account = board_account(source_account)
    owns = client is None
    http = client or new_client()
    try:
        response = request_with_retry(lambda: http.get(feed_url(account)))
        response.raise_for_status()
        rows = listed(account, response.text)
    finally:
        if owns:
            http.close()
    return JobList([
        CanonicalJob(
            source=SOURCE, company=company_name, external_id=row["id"], requisition_id=row["id"], title=row["title"],
            location=row["location"], description=row["description"], official_url=row["url"],
            employment_type=row["employment_type"] or None,
        )
        for row in rows
    ], complete=len(rows) < FULL_FEED_GUARD)


def board_rows(get_text: Callable[[str], str | None], account: str) -> list[dict[str, Any]]:
    """A board's postings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        return [{key: row[key] for key in ("id", "url", "title", "location")}
                for row in listed(account, get_text(feed_url(account)) or "")]
    except ValueError:
        return []


__all__ = ["SOURCE", "board_account", "board_name", "board_rows", "board_url", "feed_url", "fetch_trakstar_jobs",
           "listed"]
