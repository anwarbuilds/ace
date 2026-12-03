"""ClearCompany careers boards: ``https://apply.clearcompany.com/<board>`` (DIS-09, owner approved 2026-12-02).

The board page names its career site (``data-site-id``) and the source code its
own widget sends (``data-default-source``); the site's public list at
``https://careers-api.clearcompany.com/v1/<site id>`` answers every posting with
its whole description, place and requisition number. robots.txt on both hosts
disallows only ``/internal/``; ClearCompany's written terms are a contract with
its customers and say nothing against reading public job pages. Older
``<board>.hrmdirect.com`` addresses forward to the same board.

The list carries no posting date, so a posting's time is the time ACE first
sees it. A read is the whole board or nothing: a list that ends short of its own
count raises, so nothing is closed on a partial read.
"""

from __future__ import annotations

from collections.abc import Callable
import html
import re
from typing import Any
from urllib.parse import quote

import httpx

from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob
from backend.app.verification.employer_page import _flatten

SOURCE = "clearcompany"

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

TIMEOUT_SECONDS = 30.0

BOARD_HOST = "apply.clearcompany.com"
API_HOST = "careers-api.clearcompany.com"

# One request reads most boards (a 350-posting board answered whole); a larger
# board is paged and must still add up to its own count.
PAGE_SIZE = 500
MAX_PAGES = 20

# The source code the board's own widget sends when the page names none.
DEFAULT_SOURCE = "CJB-0"

# Path names on the board host that are not boards.
RESERVED = frozenset({"internal", "api", "careers", "js", "css", "images", "static", "favicon.ico", "robots.txt"})

_BOARD = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_SITE_ID = re.compile(r'data-site-id=["\']([0-9a-fA-F-]{36})["\']')
_SITE_SOURCE = re.compile(r'data-default-source=["\']([A-Za-z0-9_-]{1,40})["\']')
_TITLE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_OG_TITLE = re.compile(r'<meta\s+property=["\']og:title["\']\s+content=["\']([^"\']*)["\']', re.IGNORECASE)
_CAREERS_SUFFIX = re.compile(r"\s*[\u2013\u2014|:-]+\s*(?:careers?|jobs?|job openings?)\s*$", re.IGNORECASE)


def board_slug(account: str) -> str:
    value = (account or "").strip().strip("/").lower()
    if not _BOARD.match(value) or value in RESERVED:
        raise ValueError(f"A ClearCompany board is its name on {BOARD_HOST}; got {account!r}.")
    return value


def board_url(account: str) -> str:
    return f"https://{BOARD_HOST}/{board_slug(account)}"


def posting_url(account: str, posting_id: str) -> str:
    return f"{board_url(account)}?jobId={quote(str(posting_id), safe='-')}"


def list_url(site_id: str, *, source: str = DEFAULT_SOURCE, page: int = 0, size: int = PAGE_SIZE) -> str:
    return f"https://{API_HOST}/v1/{site_id}?pageIndex={page}&pageSize={size}&source={quote(source, safe='-_')}"


def site_of(page: str) -> tuple[str, str] | None:
    """The career site and widget source a board page names, or None."""

    found = _SITE_ID.search(page or "")
    if not found:
        return None
    source = _SITE_SOURCE.search(page or "")
    return found.group(1).lower(), (source.group(1) if source else DEFAULT_SOURCE)


def employer_of(page: str) -> str | None:
    """The company a board page names itself: "<Company> - Careers" in its title."""

    for pattern in (_TITLE, _OG_TITLE):
        found = pattern.search(page or "")
        if not found:
            continue
        name = _CAREERS_SUFFIX.sub("", " ".join(html.unescape(found.group(1)).split())).strip()
        if name and name.casefold() not in ("careers", "clearcompany", "clearco"):
            return name
    return None


def listed(get_json: Callable[[str], Any], site_id: str, source: str) -> list[dict]:
    """Every posting on one career site, or ValueError when the list does not add up."""

    rows: dict[str, dict] = {}
    total = None
    for page in range(MAX_PAGES):
        body = get_json(list_url(site_id, source=source, page=page))
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise ValueError("A ClearCompany list answered without results.")
        total = int(body.get("totalCount") or 0)
        for row in body["results"]:
            if isinstance(row, dict) and row.get("id"):
                rows.setdefault(str(row["id"]), row)
        if len(rows) >= total or not body["results"]:
            break
    if total is None or len(rows) < total:
        raise ValueError(f"A ClearCompany list ended at {len(rows)} of {total} postings.")
    return list(rows.values())


def _location(row: dict[str, Any]) -> str:
    places = []
    for place in row.get("locations") or []:
        if not isinstance(place, dict):
            continue
        if place.get("isNationwide"):
            places.append("United States" if str(place.get("country") or "US").upper() in ("US", "USA") else
                          str(place.get("country") or ""))
            continue
        parts = [str(place.get(key) or "").strip() for key in ("city", "subdivision", "country")]
        text = ", ".join(part for part in parts if part)
        if text:
            places.append(text)
    if places:
        return "; ".join(dict.fromkeys(places))
    return " ".join(str(row.get("location") or "").split())


def job_of(account: str, company_name: str, row: dict[str, Any]) -> CanonicalJob | None:
    title = " ".join(str(row.get("positionTitle") or "").split())
    if not title:
        return None
    posting = str(row["id"])
    requisition = str(row.get("userDefinedId") or "").strip() or posting
    return CanonicalJob(
        source=SOURCE,
        company=company_name,
        external_id=posting,
        requisition_id=requisition,
        title=title,
        location=_location(row),
        description=_flatten(str(row.get("description") or "")),
        official_url=posting_url(account, posting),
    )


def fetch_clearcompany_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[CanonicalJob]:
    """Read every posting on one ClearCompany board. The list carries each description, so nothing more is read."""

    del should_fetch_detail
    account = board_slug(source_account)
    owns = client is None
    http = client or httpx.Client(timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT},
                                  follow_redirects=True)

    def get_json(url: str) -> Any:
        response = request_with_retry(lambda: http.get(url, headers={"Accept": "application/json"}))
        response.raise_for_status()
        return response.json()

    try:
        page = request_with_retry(lambda: http.get(board_url(account)))
        page.raise_for_status()
        site = site_of(page.text)
        if site is None:
            raise ValueError(f"The ClearCompany board {account!r} names no career site.")
        rows = listed(get_json, *site)
    finally:
        if owns:
            http.close()
    return [job for job in (job_of(account, company_name, row) for row in rows) if job is not None]


def board_rows(get_text: Callable[[str], str | None], get_json: Callable[[str], Any], account: str) -> list[dict]:
    """A board's postings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        site = site_of(get_text(board_url(account)) or "")
        if site is None:
            return []
        rows = listed(get_json, *site)
    except ValueError:
        return []
    # The list's own fields travel with each row (descriptions left out), so any
    # employer a posting ever states is weighed like every other reader's.
    return [{**{key: value for key, value in row.items() if key != "description"}, "id": str(row["id"]),
             "title": row.get("positionTitle"), "url": posting_url(account, str(row["id"])), "location": _location(row)}
            for row in rows]


__all__ = ["SOURCE", "board_rows", "board_slug", "board_url", "employer_of", "fetch_clearcompany_jobs", "list_url",
           "listed", "posting_url", "site_of"]
