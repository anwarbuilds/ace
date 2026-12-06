"""ApplicantStack boards: ``https://<company>.applicantstack.com/x/openings`` (DIS-09, owner approved 2026-12-06).

The openings page is one table of every posting: its link, title and the
columns the employer chose (place among them, under "Location"); each
posting's page (``/x/detail/<id>``) carries a JobPosting with the whole
description and the employer. robots.txt disallows files, replies and
questions, not openings or details; Swipeclock's terms bind its customers
and say nothing against reading public job pages.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import re
from typing import Any

import httpx

from backend.app.adapters.listed_details import descriptions
from backend.app.adapters.posting_pages import client as new_client, jobposting_reader, page_title, plain
from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import ReadingStore

SOURCE = "applicantstack"

RESERVED = frozenset({"www", "app", "api", "help", "support", "status", "cdn", "assets", "public", "secure"})

FULL_LIST_GUARD = 1000

_ACCOUNT = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HEAD = re.compile(r"<thead>(.*?)</thead>", re.IGNORECASE | re.DOTALL)
_CELL_HEAD = re.compile(r"<th\b[^>]*>(.*?)</th>", re.IGNORECASE | re.DOTALL)
_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_CELL = re.compile(r"<td\b[^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
_OPENINGS = re.compile(r"^\s*(?:current\s+)?job\s+openings\s*-\s*(.+?)\s*$", re.IGNORECASE)


def board_account(account: str) -> str:
    value = (account or "").strip().lower()
    if not _ACCOUNT.match(value) or value in RESERVED:
        raise ValueError(f"An ApplicantStack account is the board's subdomain on applicantstack.com; got {account!r}.")
    return value


def board_url(account: str) -> str:
    return f"https://{board_account(account)}.applicantstack.com/x/openings"


def listed(account: str, markup: str) -> list[dict[str, str]]:
    """The postings the openings table lists. ValueError when the page is not a board."""

    account = board_account(account)
    link = re.compile(
        rf"""<a\s+href=["'](?:https?://{re.escape(account)}\.applicantstack\.com)?/x/detail/([A-Za-z0-9]{{6,20}})["'][^>]*>(.*?)</a>""",
        re.IGNORECASE | re.DOTALL,
    )
    if "/x/detail/" not in (markup or "") and "applicantstack" not in (markup or "").lower():
        raise ValueError("The page is not an ApplicantStack board.")
    head = _HEAD.search(markup or "")
    columns = [plain(cell).lower() for cell in _CELL_HEAD.findall(head.group(1))] if head else []
    where = next((index for index, name in enumerate(columns) if name in ("location", "locations", "city")), None)
    rows: dict[str, dict[str, str]] = {}
    for row in _ROW.findall(markup or ""):
        found = link.search(row)
        if not found:
            continue
        title = plain(found.group(2))
        if not title:
            continue
        cells = _CELL.findall(row)
        rows.setdefault(found.group(1), {
            "id": found.group(1),
            "url": f"https://{account}.applicantstack.com/x/detail/{found.group(1)}",
            "title": title,
            "location": plain(cells[where]) if where is not None and where < len(cells) else "",
        })
    return list(rows.values())


def board_name(markup: str) -> str | None:
    """The company the openings page names: "Current Job Openings - <Company>"."""

    found = _OPENINGS.match(page_title(markup))
    return found.group(1) if found else None


def fetch_applicantstack_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[CanonicalJob]:
    """Read every posting on one ApplicantStack board."""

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
    """A board's postings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        return listed(account, get_text(board_url(account)) or "")
    except ValueError:
        return []


__all__ = ["SOURCE", "board_account", "board_name", "board_rows", "board_url", "fetch_applicantstack_jobs", "listed"]
