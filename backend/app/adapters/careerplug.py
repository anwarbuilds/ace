"""CareerPlug boards: ``https://<company>.careerplug.com/jobs`` (DIS-09, owner approved 2026-12-06).

The board lists its postings thirty to a page (``/jobs?page=2`` and on), each
with its link, title, place and hours; each posting's page (``/jobs/<id>``)
carries a JobPosting with the whole description and the employer. robots.txt
disallows ``/j/``, ``/jobs.js`` and account pages, not the board or its
postings; CareerPlug's terms bind its customers and users and say nothing
against reading public job pages. Many CareerPlug boards are franchises or
staffing firms; the usual agency check keeps agencies out.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import html
import re
from typing import Any

import httpx

from backend.app.adapters.listed_details import descriptions
from backend.app.adapters.posting_pages import client as new_client, jobposting_reader, page_title, plain
from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import ReadingStore

SOURCE = "careerplug"

RESERVED = frozenset({"www", "app", "api", "help", "support", "status", "blog", "cdn", "assets", "go", "info",
                      "partners", "jobs", "careers"})

# Pages read at most; a board with more stops there as a partial read that closes nothing.
MAX_PAGES = 25

_ACCOUNT = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ROW = re.compile(
    r"""<a\s+aria-label=["']([^"']*)["']\s+href=["']/jobs/(\d{1,12})["']\s*>(.*?)</a>""",
    re.IGNORECASE | re.DOTALL,
)
_NAME = re.compile(r"""<span\s+class=["']name["']\s*>(.*?)</span>""", re.IGNORECASE | re.DOTALL)
_TYPE = re.compile(r"""class=["']job-type[^"']*["'][^>]*>(.*?)</div>\s*</div>""", re.IGNORECASE | re.DOTALL)
_NEXT = re.compile(r"""<a\s[^>]*rel=["']next["'][^>]*href=["']/jobs\?page=(\d{1,4})["']""", re.IGNORECASE)
_LABEL = re.compile(r"<span[^>]*job-row-title[^>]*>.*?</span>", re.IGNORECASE | re.DOTALL)
_CAREERS = re.compile(r"\s+(?:careers?|jobs?)\s*$", re.IGNORECASE)


def board_account(account: str) -> str:
    value = (account or "").strip().lower()
    if not _ACCOUNT.match(value) or value in RESERVED:
        raise ValueError(f"A CareerPlug account is the board's subdomain on careerplug.com; got {account!r}.")
    return value


def board_url(account: str, page: int = 1) -> str:
    base = f"https://{board_account(account)}.careerplug.com/jobs"
    return base if page <= 1 else f"{base}?page={page}"


def listed(account: str, markup: str) -> list[dict[str, str]]:
    """The postings one board page lists. ValueError when the page is not a board."""

    board_account(account)
    if "careerplug" not in (markup or "").lower():
        raise ValueError("The page is not a CareerPlug board.")
    rows: dict[str, dict[str, str]] = {}
    for label, number, inner in _ROW.findall(markup or ""):
        name = _NAME.search(inner)
        title = plain(name.group(1)) if name else ""
        if not title:
            continue
        label = plain(label)
        place = label[len(title) + 4:] if label.lower().startswith(title.lower() + " in ") else ""
        hours = _TYPE.search(inner)
        rows.setdefault(number, {
            "id": number,
            "url": f"https://{board_account(account)}.careerplug.com/jobs/{number}",
            "title": title,
            "location": place,
            "hours": plain(_LABEL.sub(" ", hours.group(1))) if hours else "",
        })
    return list(rows.values())


def next_page(markup: str) -> int | None:
    found = _NEXT.search(markup or "")
    return int(found.group(1)) if found else None


def board_name(markup: str) -> str | None:
    """The company a board page names in its title: "<Company>" or "<Company> Careers"."""

    name = _CAREERS.sub("", page_title(markup)).strip()
    return html.unescape(name) or None


def _employment(hours: str) -> str | None:
    text = hours.lower()
    if "full" in text and "part" not in text:
        return "full-time"
    if "part" in text and "full" not in text:
        return "part-time"
    return None


def fetch_careerplug_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[CanonicalJob]:
    """Read every posting on one CareerPlug board, page by page."""

    account = board_account(source_account)
    store = store or ReadingStore()
    owns = client is None
    http = client or new_client()
    rows: dict[str, dict[str, str]] = {}
    complete = True
    try:
        page = 1
        while True:
            response = request_with_retry(lambda: http.get(board_url(account, page)))
            response.raise_for_status()
            for row in listed(account, response.text):
                rows.setdefault(row["id"], row)
            following = next_page(response.text)
            if following is None or following <= page:
                break
            if following > MAX_PAGES:
                complete = False
                break
            page = following
        found = descriptions([(row["url"], row["title"]) for row in rows.values()], jobposting_reader(http),
                             should_fetch_detail=should_fetch_detail, store=store, now=now())
    finally:
        if owns:
            http.close()
    return JobList([
        CanonicalJob(
            source=SOURCE, company=company_name, external_id=row["id"], requisition_id=row["id"], title=row["title"],
            location=row["location"], description=found.get(row["url"], ""), official_url=row["url"],
            employment_type=_employment(row["hours"]),
        )
        for row in rows.values()
    ], complete=complete)


def board_rows(get_text: Callable[[str], str | None], account: str) -> list[dict[str, Any]]:
    """A board's first page as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        return listed(account, get_text(board_url(account)) or "")
    except ValueError:
        return []


__all__ = ["SOURCE", "board_account", "board_name", "board_rows", "board_url", "fetch_careerplug_jobs", "listed",
           "next_page"]
