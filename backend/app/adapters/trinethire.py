"""TriNet Hire boards: ``https://app.trinethire.com/companies/<id>-<name>/jobs`` (DIS-09, owner approved 2026-12-06).

The board page is one table of every posting: its link, title, type and
place; each posting's page holds the whole description in its
``job-descr content`` block (no JobPosting, no date). robots.txt allows
every page, with a content signal that allows search and forbids AI
training; TriNet's website terms speak for trinet.com, not this site.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import re
from typing import Any

import httpx

from backend.app.adapters.listed_details import descriptions
from backend.app.adapters.posting_pages import client as new_client, page_title, plain
from backend.app.adapters.retry import request_with_retry
from backend.app.adapters.sitemap_jobs import page_block
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import READ, UNREACHABLE, Reading, ReadingStore, _flatten

SOURCE = "trinethire"

HOST = "app.trinethire.com"

FULL_LIST_GUARD = 1000

_ACCOUNT = re.compile(r"^\d{1,10}-[a-z0-9](?:[a-z0-9-]{0,120}[a-z0-9])?$")
_ROW = re.compile(r"<tr\b[^>]*class=[\"'][^\"']*\bjob\b[^\"']*[\"'][^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_TYPE = re.compile(r"<td\b[^>]*class=[\"']type[\"'][^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
_PLACE = re.compile(r"<td\b[^>]*class=[\"']location[\"'][^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
_CAREERS_AT = re.compile(r"^\s*careers\s+at\s+(.+?)\s*$", re.IGNORECASE)

EMPLOYMENT_TYPES = {"full-time": "full-time", "part-time": "part-time", "contract": "contract",
                    "temporary": "contract", "internship": "internship", "intern": "internship"}


def board_account(account: str) -> str:
    value = (account or "").strip().lower()
    if not _ACCOUNT.match(value):
        raise ValueError(f"A TriNet Hire account is the board's '<id>-<name>' on {HOST}; got {account!r}.")
    return value


def board_url(account: str) -> str:
    return f"https://{HOST}/companies/{board_account(account)}/jobs"


def listed(account: str, markup: str) -> list[dict[str, str]]:
    """The postings a board page lists. ValueError when the page is not a TriNet Hire board."""

    account = board_account(account)
    link = re.compile(
        rf"""<a\b[^>]*href=["'](?:https?://{re.escape(HOST)})?/companies/{re.escape(account)}/jobs/(\d{{1,12}})(-[a-z0-9-]*)?["'][^>]*>(.*?)</a>""",
        re.IGNORECASE | re.DOTALL,
    )
    if f"/companies/{account}/jobs" not in (markup or ""):
        raise ValueError("The page is not a TriNet Hire board.")
    rows: dict[str, dict[str, str]] = {}
    for row in _ROW.findall(markup or ""):
        found = link.search(row)
        if not found:
            continue
        title = plain(found.group(3))
        if not title:
            continue
        kind = _TYPE.search(row)
        place = _PLACE.search(row)
        rows.setdefault(found.group(1), {
            "id": found.group(1),
            "url": f"https://{HOST}/companies/{account}/jobs/{found.group(1)}{found.group(2) or ''}",
            "title": title,
            "location": plain(place.group(1)) if place else "",
            "employment_type": EMPLOYMENT_TYPES.get(plain(kind.group(1)).lower(), "") if kind else "",
        })
    return list(rows.values())


def board_name(markup: str) -> str | None:
    """The company a board page names: "Careers at <Company>"."""

    found = _CAREERS_AT.match(page_title(markup))
    return found.group(1) if found else None


def description_of(markup: str) -> str:
    block = page_block(markup or "", "job-descr content")
    return _flatten(block) if block else ""


def _detail(http: httpx.Client, url: str) -> Reading:
    try:
        response = request_with_retry(lambda: http.get(url))
    except httpx.HTTPError:
        return Reading(UNREACHABLE)
    if response.status_code != 200:
        return Reading(UNREACHABLE)
    text = description_of(response.text)
    return Reading(READ, text) if text else Reading(UNREACHABLE)


def fetch_trinethire_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[CanonicalJob]:
    """Read every posting on one TriNet Hire board."""

    account = board_account(source_account)
    store = store or ReadingStore()
    owns = client is None
    http = client or new_client()
    try:
        response = request_with_retry(lambda: http.get(board_url(account)))
        response.raise_for_status()
        rows = listed(account, response.text)
        found = descriptions([(row["url"], row["title"]) for row in rows], lambda url: _detail(http, url),
                             should_fetch_detail=should_fetch_detail, store=store, now=now())
    finally:
        if owns:
            http.close()
    return JobList([
        CanonicalJob(
            source=SOURCE, company=company_name, external_id=row["id"], requisition_id=row["id"], title=row["title"],
            location=row["location"], description=found.get(row["url"], ""), official_url=row["url"],
            employment_type=row["employment_type"] or None,
        )
        for row in rows
    ], complete=len(rows) < FULL_LIST_GUARD)


def board_rows(get_text: Callable[[str], str | None], account: str) -> list[dict[str, Any]]:
    """A board's postings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        return [{key: row[key] for key in ("id", "url", "title", "location")}
                for row in listed(account, get_text(board_url(account)) or "")]
    except ValueError:
        return []


__all__ = ["HOST", "SOURCE", "board_account", "board_name", "board_rows", "board_url", "description_of",
           "fetch_trinethire_jobs", "listed"]
