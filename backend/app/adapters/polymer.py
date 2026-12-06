"""Polymer job boards: ``https://jobs.polymer.co/<company>`` (DIS-09, owner approved 2026-12-06).

The board page lists every posting with its link, title, type and place, and
names its company in its header; each posting's page
(``/<company>/<id>``) carries a JobPosting with the whole description, the
employer and the date. robots.txt is empty; Polymer's terms forbid only
automated tools that impair its service.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import re
from typing import Any

import httpx

from backend.app.adapters.listed_details import descriptions
from backend.app.adapters.posting_pages import client as new_client, jobposting_reader, plain
from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import ReadingStore

SOURCE = "polymer"

HOST = "jobs.polymer.co"

RESERVED = frozenset({"packs", "api", "assets", "users", "user", "login", "signup", "admin", "jobs", "search",
                      "robots.txt", "sitemap.xml", "favicon.ico", "privacy", "terms", "rails"})

FULL_LIST_GUARD = 1000

_ACCOUNT = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,80}[a-z0-9])?$")
_ITEM = re.compile(r"<li\s+class=[\"']job-list-item[\"']\s*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_TITLE = re.compile(r"<h3\s+class=[\"']job-list-item__title[\"']\s*>(.*?)</h3>", re.IGNORECASE | re.DOTALL)
_TRAITS = re.compile(r"<ul\s+class=[\"']job-list-item__traits[\"']\s*>(.*?)</ul>", re.IGNORECASE | re.DOTALL)
_TRAIT = re.compile(r"<li\b[^>]*>(.*?)</li>", re.IGNORECASE | re.DOTALL)
_HEADER = re.compile(r"class=[\"']header__company[\"'][^>]*>.*?<h1>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_SVG = re.compile(r"<svg\b.*?</svg>", re.IGNORECASE | re.DOTALL)

EMPLOYMENT_TYPES = {"full-time": "full-time", "part-time": "part-time", "contract": "contract",
                    "contractor": "contract", "temporary": "contract", "internship": "internship"}


def board_account(account: str) -> str:
    value = (account or "").strip().lower()
    if not _ACCOUNT.match(value) or value in RESERVED:
        raise ValueError(f"A Polymer account is the board's name on {HOST}; got {account!r}.")
    return value


def board_url(account: str) -> str:
    return f"https://{HOST}/{board_account(account)}"


def listed(account: str, markup: str) -> list[dict[str, str]]:
    """The postings a board page lists. ValueError when the page is not a Polymer board."""

    account = board_account(account)
    link = re.compile(rf"""href=["'](?:https?://{re.escape(HOST)})?/{re.escape(account)}/(\d{{1,12}})["']""", re.IGNORECASE)
    if "job-list" not in (markup or "") and "polymer" not in (markup or "").lower():
        raise ValueError("The page is not a Polymer board.")
    rows: dict[str, dict[str, str]] = {}
    for item in _ITEM.findall(markup or ""):
        found = link.search(item)
        title = _TITLE.search(item)
        title = plain(title.group(1)) if title else ""
        if not found or not title:
            continue
        traits = _TRAITS.search(item)
        values = [plain(_SVG.sub(" ", value)) for value in _TRAIT.findall(traits.group(1))] if traits else []
        kind = next((value for value in values if value.lower() in EMPLOYMENT_TYPES), "")
        place = next((value for value in values if value and value != kind), "")
        rows.setdefault(found.group(1), {
            "id": found.group(1),
            "url": f"https://{HOST}/{account}/{found.group(1)}",
            "title": title,
            "location": place,
            "employment_type": EMPLOYMENT_TYPES.get(kind.lower(), ""),
        })
    return list(rows.values())


def board_name(markup: str) -> str | None:
    """The company a board page's header names."""

    found = _HEADER.search(markup or "")
    return plain(found.group(1)) or None if found else None


def fetch_polymer_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[CanonicalJob]:
    """Read every posting on one Polymer board."""

    account = board_account(source_account)
    store = store or ReadingStore()
    owns = client is None
    http = client or new_client()
    try:
        response = request_with_retry(lambda: http.get(board_url(account)))
        response.raise_for_status()
        rows = listed(account, response.text)
        found = descriptions([(row["url"], row["title"]) for row in rows], jobposting_reader(http),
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


__all__ = ["HOST", "SOURCE", "board_account", "board_name", "board_rows", "board_url", "fetch_polymer_jobs", "listed"]
