"""Freshteam career sites: ``https://<company>.freshteam.com/jobs`` (DIS-09, owner approved 2026-12-06).

The jobs page lists every posting with its link, title and place; each
posting's page (``/jobs/<id>/<title>``) carries a JobPosting with the whole
description, the employer and the date. robots.txt allows ``/jobs`` and
nothing else; Freshworks' website terms forbid copying its sites for
distribution, nothing about reading public job pages. The jobs page does not
name its company, so a board's employer is what its postings' JobPosting
names.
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

SOURCE = "freshteam"

RESERVED = frozenset({"www", "app", "api", "help", "support", "status", "cdn", "assets", "assets1", "login",
                      "signup", "blog", "developers"})

FULL_LIST_GUARD = 1000

_ACCOUNT = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_CARD = re.compile(
    r"""<a\s+href=["']/jobs/([A-Za-z0-9_-]{6,20})/([^"'<>\s]*)["']([^>]*)>(.*?)</a>""",
    re.IGNORECASE | re.DOTALL,
)
_TITLE = re.compile(r"""<div\s+class=["']job-title["']\s*>(.*?)</div>""", re.IGNORECASE | re.DOTALL)
_PLACE = re.compile(r"""<div\s+class=["']location-info["']\s*>(.*?)(?:<br\s*/?>|</div>)""", re.IGNORECASE | re.DOTALL)
_DATA_PLACE = re.compile(r"""data-portal-location=["']([^"']*)["']""", re.IGNORECASE)


def board_account(account: str) -> str:
    value = (account or "").strip().lower()
    if not _ACCOUNT.match(value) or value in RESERVED:
        raise ValueError(f"A Freshteam account is the site's subdomain on freshteam.com; got {account!r}.")
    return value


def board_url(account: str) -> str:
    return f"https://{board_account(account)}.freshteam.com/jobs"


def listed(account: str, markup: str) -> list[dict[str, str]]:
    """The postings a jobs page lists. ValueError when the page is not a Freshteam site."""

    account = board_account(account)
    if "freshteam" not in (markup or "").lower():
        raise ValueError("The page is not a Freshteam career site.")
    rows: dict[str, dict[str, str]] = {}
    for number, slug, attributes, inner in _CARD.findall(markup or ""):
        title = _TITLE.search(inner)
        title = plain(title.group(1)) if title else ""
        if not title:
            continue
        place = _PLACE.search(inner)
        where = plain(place.group(1)) if place else ""
        if not where:
            data = _DATA_PLACE.search(attributes)
            where = plain(data.group(1)) if data else ""
        rows.setdefault(number, {
            "id": number,
            "url": f"https://{account}.freshteam.com/jobs/{number}/{slug}",
            "title": title,
            "location": where,
        })
    return list(rows.values())


def fetch_freshteam_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[CanonicalJob]:
    """Read every posting on one Freshteam career site."""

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
        )
        for row in rows
    ], complete=len(rows) < FULL_LIST_GUARD)


def board_rows(get_text: Callable[[str], str | None], account: str) -> list[dict[str, Any]]:
    """A site's postings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        return listed(account, get_text(board_url(account)) or "")
    except ValueError:
        return []


__all__ = ["SOURCE", "board_account", "board_rows", "board_url", "fetch_freshteam_jobs", "listed"]
