"""JazzHR career pages: ``https://<company>.applytojob.com/apply`` (DIS-09, owner approved 2026-12-03).

The board page lists every posting with its link, title and place; each
posting's page (``/apply/<id>/<title>``) carries a JobPosting with the whole
description, the employer and the posting date. robots.txt disallows only
``/cb``; JazzHR's terms are a contract with its customers and say nothing
against reading public job pages. Descriptions are read only for titles the
gate could pass and kept in the shared reading store. Many JazzHR boards
belong to staffing agencies; the usual agency check keeps them out.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import html
import re
from typing import Any

import httpx

from backend.app.adapters.listed_details import descriptions
from backend.app.adapters.retry import request_with_retry
from backend.app.adapters.sitemap_jobs import parse_posting_page
from backend.app.models.job import CanonicalJob
from backend.app.verification.employer_page import READ, UNREACHABLE, Reading, ReadingStore, _flatten

SOURCE = "jazzhr"

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

TIMEOUT_SECONDS = 30.0

RESERVED = frozenset({"www", "app", "api", "help", "support", "status", "cdn", "assets"})

_ACCOUNT = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TITLE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_CAREER_PAGE = re.compile(r"\s*-\s*(?:career page|careers?|jobs?)\s*$", re.IGNORECASE)


def board_account(account: str) -> str:
    value = (account or "").strip().lower()
    if not _ACCOUNT.match(value) or value in RESERVED:
        raise ValueError(f"A JazzHR account is the board's subdomain on applytojob.com; got {account!r}.")
    return value


def board_url(account: str) -> str:
    return f"https://{board_account(account)}.applytojob.com/apply"


def listed(account: str, markup: str) -> list[dict[str, str]]:
    """The postings a board page lists: id, link, title and place. ValueError when the page is not a board."""

    host = re.escape(f"{board_account(account)}.applytojob.com")
    posting = re.compile(
        rf"""<a\s+href=["'](https?://{host}/apply/([A-Za-z0-9]{{6,20}})/[^"'<>\s]*)["']\s*>\s*(.*?)\s*</a>""",
        re.IGNORECASE | re.DOTALL,
    )
    if "applytojob.com/apply" not in (markup or "") and "resumator" not in (markup or "").lower():
        raise ValueError("The page is not a JazzHR board.")
    rows: dict[str, dict[str, str]] = {}
    matches = list(posting.finditer(markup or ""))
    for index, found in enumerate(matches):
        title = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", found.group(3))).split())
        if not title:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markup)
        place = re.search(r"fa-map-marker['\"][^>]*>\s*</i>\s*([^<]{1,160})<", markup[found.end():end])
        rows.setdefault(found.group(2), {
            "id": found.group(2),
            "url": found.group(1).split("?", 1)[0],
            "title": title,
            "location": " ".join(html.unescape(place.group(1)).split()) if place else "",
        })
    return list(rows.values())


def board_name(markup: str) -> str | None:
    """The name a board page gives itself: "<Company> - Career Page"."""

    found = _TITLE.search(markup or "")
    if not found:
        return None
    name = _CAREER_PAGE.sub("", " ".join(html.unescape(found.group(1)).split())).strip()
    return name or None


def employer_of(markup: str) -> str | None:
    """The employer a posting page's own JobPosting names."""

    organization = (parse_posting_page(markup or "") or {}).get("hiringOrganization")
    name = organization.get("name") if isinstance(organization, dict) else None
    return " ".join(str(name).split()) or None if name else None


def _detail(http: httpx.Client, url: str) -> Reading:
    try:
        response = request_with_retry(lambda: http.get(url))
    except httpx.HTTPError:
        return Reading(UNREACHABLE)
    if response.status_code != 200:
        return Reading(UNREACHABLE)
    posting = parse_posting_page(response.text) or {}
    text = _flatten(str(posting.get("description") or ""))
    return Reading(READ, text) if text else Reading(UNREACHABLE)


def fetch_jazzhr_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[CanonicalJob]:
    """Read every posting on one JazzHR board."""

    account = board_account(source_account)
    store = store or ReadingStore()
    owns = client is None
    http = client or httpx.Client(timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
    try:
        response = request_with_retry(lambda: http.get(board_url(account)))
        response.raise_for_status()
        rows = listed(account, response.text)
        found = descriptions([(row["url"], row["title"]) for row in rows], lambda url: _detail(http, url),
                             should_fetch_detail=should_fetch_detail, store=store, now=now())
    finally:
        if owns:
            http.close()
    return [
        CanonicalJob(
            source=SOURCE, company=company_name, external_id=row["id"], requisition_id=row["id"], title=row["title"],
            location=row["location"], description=found.get(row["url"], ""), official_url=row["url"],
        )
        for row in rows
    ]


def board_rows(get_text: Callable[[str], str | None], account: str) -> list[dict[str, Any]]:
    """A board's postings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        return listed(account, get_text(board_url(account)) or "")
    except ValueError:
        return []


__all__ = ["SOURCE", "board_account", "board_name", "board_rows", "board_url", "employer_of", "fetch_jazzhr_jobs",
           "listed"]
