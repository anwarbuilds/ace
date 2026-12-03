"""Recruitee career sites: ``https://<company>.recruitee.com`` (DIS-09, owner approved 2026-12-03).

Recruitee documents a public careers-site API: ``/api/offers/`` answers every
published offer with its company, title, place, employment type, publication
time, whole description and requirements, in one request. robots.txt
disallows only ``/v/``; Recruitee's (Tellent's) terms are a contract with
subscribers and treat career-site content as public. One answer is the whole
site; a list of ``FULL_LIST_GUARD`` offers or more is stored as a partial read
and closes nothing.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
import re
from typing import Any

import httpx

from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import _flatten

SOURCE = "recruitee"

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

TIMEOUT_SECONDS = 30.0

FULL_LIST_GUARD = 1000

RESERVED = frozenset({"www", "app", "api", "docs", "help", "support", "status", "blog", "careers", "cdn", "assets"})

_HOST = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def site_host(account: str) -> str:
    """A Recruitee board is its career site's host."""

    value = (account or "").strip().strip("/").lower()
    value = re.sub(r"^https?://", "", value).split("/", 1)[0]
    if not _HOST.match(value):
        raise ValueError(f"A Recruitee board is its career site's host; got {account!r}.")
    if value.endswith(".recruitee.com") and value.removesuffix(".recruitee.com") in RESERVED:
        raise ValueError(f"{value!r} is not a company's career site.")
    return value


def list_url(account: str) -> str:
    return f"https://{site_host(account)}/api/offers/"


def listed(body: Any) -> list[dict[str, Any]]:
    """The published offers a list answer holds, or ValueError when it is not one."""

    if not isinstance(body, dict) or not isinstance(body.get("offers"), list):
        raise ValueError("The answer is not a Recruitee offers list.")
    return [row for row in body["offers"]
            if isinstance(row, dict) and row.get("id") and str(row.get("status") or "published") == "published"]


def employment_type(code: Any) -> str | None:
    value = str(code or "").strip().lower()
    for prefix, kind in (("fulltime", "full-time"), ("parttime", "part-time"), ("intern", "internship"),
                         ("trainee", "internship"), ("contract", "contract"), ("freelance", "contract"),
                         ("temporary", "contract")):
        if value.startswith(prefix):
            return kind
    return None


def _published(value: Any) -> datetime | None:
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _location(row: dict[str, Any]) -> str:
    text = " ".join(str(row.get("location") or "").split())
    if not text:
        parts = [str(row.get(key) or "").strip() for key in ("city", "state_name", "country")]
        text = ", ".join(part for part in parts if part)
    if row.get("remote"):
        text = f"{text} (Remote)" if text else "Remote"
    return text


def job_of(company_name: str, row: dict[str, Any]) -> CanonicalJob | None:
    title = " ".join(str(row.get("title") or "").split())
    url = str(row.get("careers_url") or "").strip()
    if not title or not url:
        return None
    posting = str(row["id"])
    text = "\n".join(part for part in (str(row.get("description") or ""), str(row.get("requirements") or "")) if part)
    employer = " ".join(str(row.get("company_name") or "").split())
    return CanonicalJob(
        source=SOURCE,
        company=company_name,
        external_id=posting,
        requisition_id=posting,
        title=title,
        location=_location(row),
        description=_flatten(text),
        official_url=url,
        posted_at=_published(row.get("published_at")),
        employment_type=employment_type(row.get("employment_type_code")),
        hiring_organizations=(employer,) if employer else (),
    )


def fetch_recruitee_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    client: httpx.Client | None = None,
) -> JobList:
    """Read every published offer on one Recruitee career site."""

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
            raise ValueError("The answer is not a Recruitee offers list.") from error
    finally:
        if owns:
            http.close()
    jobs = [job for job in (job_of(company_name, row) for row in rows) if job is not None]
    return JobList(jobs, complete=len(rows) < FULL_LIST_GUARD)


def company_of(body: Any) -> str | None:
    """The company a site's offers name, the most common one when several do."""

    try:
        rows = listed(body)
    except ValueError:
        return None
    names = Counter(" ".join(str(row.get("company_name") or "").split()) for row in rows)
    names.pop("", None)
    return names.most_common(1)[0][0] if names else None


def board_rows(get_json: Callable[[str], Any], account: str) -> list[dict]:
    """A site's offers as plain rows, for the add routes' sample reads; empty when it does not read."""

    try:
        rows = listed(get_json(list_url(account)))
    except ValueError:
        return []
    return [{"id": str(row["id"]), "title": row.get("title"), "url": row.get("careers_url"), "location": _location(row),
             **({"hiringOrganization": {"name": row["company_name"]}} if row.get("company_name") else {})} for row in rows]


__all__ = ["FULL_LIST_GUARD", "SOURCE", "board_rows", "company_of", "employment_type", "fetch_recruitee_jobs",
           "list_url", "listed", "site_host"]
