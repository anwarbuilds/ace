"""Pinpoint career sites: ``https://<company>.pinpointhq.com`` (DIS-09, owner approved 2026-12-03).

Every Pinpoint career site answers ``/postings.json``: each posting's title,
link, description, key responsibilities, skills, employment type, workplace,
place, pay and requisition, in one request. robots.txt disallows only
``/mydata``, ``/admin`` and ``/companies``; Pinpoint publishes no website terms
beyond its company legal page and customer contracts. A posting carries no
publication date, so its time is the time ACE first sees it.

One answer is the whole site: Impulse Space's list held 218 postings
(2026-12-03), an uneven number well past any page size. A list of
``FULL_LIST_GUARD`` postings or more is still stored as a partial read and
closes nothing, in case a very large site stops at a limit.
"""

from __future__ import annotations

from collections.abc import Callable
import html
import re
from typing import Any

import httpx

from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import _flatten

SOURCE = "pinpoint"

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

TIMEOUT_SECONDS = 30.0

FULL_LIST_GUARD = 1000

RESERVED = frozenset({"www", "app", "api", "help", "support", "status", "docs", "developers", "blog", "assets", "cdn"})

EMPLOYMENT_TYPES = {
    "full_time": "full-time",
    "part_time": "part-time",
    "contract": "contract",
    "contractor": "contract",
    "fixed_term": "contract",
    "temporary": "contract",
    "internship": "internship",
    "intern": "internship",
    "apprenticeship": "internship",
}

_HOST = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_TITLE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_OG_TITLE = re.compile(r'<meta\s+property=["\']og:title["\']\s+content=["\']([^"\']*)["\']', re.IGNORECASE)
_CAREERS_AT = re.compile(r"^(?:careers|jobs)\s+at\s+(.+?)(?:\s*\|.*)?$", re.IGNORECASE)


def site_host(account: str) -> str:
    """A Pinpoint board is its career site's host."""

    value = (account or "").strip().strip("/").lower()
    value = re.sub(r"^https?://", "", value).split("/", 1)[0]
    if not _HOST.match(value):
        raise ValueError(f"A Pinpoint board is its career site's host; got {account!r}.")
    if value.endswith(".pinpointhq.com") and value.removesuffix(".pinpointhq.com") in RESERVED:
        raise ValueError(f"{value!r} is not a company's career site.")
    return value


def list_url(account: str) -> str:
    return f"https://{site_host(account)}/postings.json"


def site_url(account: str) -> str:
    return f"https://{site_host(account)}/"


def listed(body: Any) -> list[dict[str, Any]]:
    """The postings a list answer holds, or ValueError when it is not one."""

    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise ValueError("The answer is not a Pinpoint postings list.")
    return [row for row in body["data"] if isinstance(row, dict) and row.get("id")]


def _section(header: Any, text: Any) -> str:
    body = str(text or "").strip()
    if not body:
        return ""
    title = " ".join(str(header or "").split())
    return (f"<h3>{html.escape(title)}</h3>" if title else "") + body


def _description(row: dict[str, Any]) -> str:
    parts = [
        str(row.get("description") or ""),
        _section(row.get("key_responsibilities_header"), row.get("key_responsibilities")),
        _section(row.get("skills_knowledge_expertise_header"), row.get("skills_knowledge_expertise")),
        _section(row.get("benefits_header"), row.get("benefits")),
    ]
    return _flatten("\n".join(part for part in parts if part))


def _location(row: dict[str, Any]) -> str:
    place = row.get("location") if isinstance(row.get("location"), dict) else {}
    text = " ".join(str(place.get("name") or "").split())
    province = " ".join(str(place.get("province") or "").split())
    # A place named by its city alone ("Mojave") carries its state in "province".
    if province and "," not in text and province.casefold() not in text.casefold():
        text = f"{text}, {province}" if text else province
    if not text:
        text = " ".join(str(place.get("city") or "").split())
    if str(row.get("workplace_type") or "").lower() == "remote":
        text = f"{text} (Remote)" if text else "Remote"
    return text


def job_of(account: str, company_name: str, row: dict[str, Any]) -> CanonicalJob | None:
    title = " ".join(str(row.get("title") or "").split())
    if not title:
        return None
    posting = str(row["id"])
    job = row.get("job") if isinstance(row.get("job"), dict) else {}
    url = str(row.get("url") or "").strip() or f"https://{site_host(account)}{row.get('path') or ''}"
    return CanonicalJob(
        source=SOURCE,
        company=company_name,
        external_id=posting,
        requisition_id=str(job.get("requisition_id") or "").strip() or posting,
        title=title,
        location=_location(row),
        description=_description(row),
        official_url=url,
        employment_type=EMPLOYMENT_TYPES.get(str(row.get("employment_type") or "").strip().lower()),
    )


def fetch_pinpoint_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    client: httpx.Client | None = None,
) -> JobList:
    """Read every posting on one Pinpoint career site. The list carries each description, so nothing more is read."""

    del should_fetch_detail
    owns = client is None
    http = client or httpx.Client(timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                                  follow_redirects=True)
    try:
        response = request_with_retry(lambda: http.get(list_url(source_account)))
        response.raise_for_status()
        try:
            rows = listed(response.json())
        except ValueError as error:
            raise ValueError("The answer is not a Pinpoint postings list.") from error
    finally:
        if owns:
            http.close()
    jobs = [job for job in (job_of(source_account, company_name, row) for row in rows) if job is not None]
    return JobList(jobs, complete=len(rows) < FULL_LIST_GUARD)


def site_name(page: str) -> str | None:
    """The company a career site names itself: "Careers at <Company>" or "Jobs at <Company> | ..."."""

    for pattern in (_OG_TITLE, _TITLE):
        found = pattern.search(page or "")
        if not found:
            continue
        named = _CAREERS_AT.match(" ".join(html.unescape(found.group(1)).split()))
        if named and named.group(1).strip():
            return named.group(1).strip()
    return None


def board_rows(get_json: Callable[[str], Any], account: str) -> list[dict]:
    """A site's postings as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        rows = listed(get_json(list_url(account)))
    except ValueError:
        return []
    return [{**{key: value for key, value in row.items() if key not in ("description", "key_responsibilities",
                                                                       "skills_knowledge_expertise", "benefits")},
             "id": str(row["id"]), "title": row.get("title"), "location": _location(row)} for row in rows]


__all__ = ["FULL_LIST_GUARD", "SOURCE", "board_rows", "fetch_pinpoint_jobs", "list_url", "listed", "site_host",
           "site_name", "site_url"]
