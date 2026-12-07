"""isolved Talent Acquisition boards: ``https://<company>.applicantpro.com/jobs/`` and
``https://<company>.isolvedhire.com/jobs/`` (DIS-09, owner approved 2026-12-06).

ApplicantPro and iSolvedHire are one system under two names. The board page
carries its site number and list settings; the list itself answers as JSON
from ``/core/jobs/<site number>?getParams=<settings>``, the same request the
page makes: each posting's id, title, place, type and link. Each posting's
page (``/jobs/<id>``) carries a JobPosting with the whole description and
the employer. robots.txt disallows only admin, stats and internal pages;
isolved's terms forbid copying its own website, nothing about reading public
job pages. A posting's list date is a date without a time, so it is not used.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import json
import re
from typing import Any
from urllib.parse import quote

import httpx

from backend.app.adapters.listed_details import descriptions
from backend.app.adapters.posting_pages import client as new_client, jobposting_reader, page_title, plain
from backend.app.adapters.retry import request_with_retry
from backend.app.models.job import CanonicalJob, JobList
from backend.app.verification.employer_page import ReadingStore

SOURCE = "applicantpro"

DOMAINS = ("applicantpro.com", "isolvedhire.com")

RESERVED = frozenset({"www", "feeds", "admin", "app", "api", "help", "support", "status", "cdn", "assets", "secure",
                      "login", "my"})

FULL_LIST_GUARD = 1000

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_DOMAIN_ID = re.compile(r"\bdomainId\s*:\s*(\d{1,10})\b")
_SETTINGS = re.compile(r"\bgetParams\s*:\s*(?=\{)")
_SITE_NAME = re.compile(r'"career_site_name"\s*:\s*"((?:[^"\\]|\\.){1,200})"')
_LISTINGS = re.compile(r"^\s*job listings\s*-\s*(.+?)(?:\s+jobs)?\s*$", re.IGNORECASE)


def site_host(account: str) -> str:
    """The board's host: <company>.applicantpro.com or <company>.isolvedhire.com."""

    value = (account or "").strip().lower().removeprefix("https://").removeprefix("http://").split("/", 1)[0]
    for domain in DOMAINS:
        if value.endswith("." + domain):
            label = value.removesuffix("." + domain)
            if _LABEL.match(label) and label not in RESERVED:
                return value
    raise ValueError(f"An ApplicantPro account is a board host on {' or '.join(DOMAINS)}; got {account!r}.")


def board_url(account: str) -> str:
    return f"https://{site_host(account)}/jobs/"


def list_settings(markup: str) -> tuple[str, dict]:
    """The site number and list settings a board page gives its job list. ValueError when it is not a board."""

    number = _DOMAIN_ID.search(markup or "")
    settings = _SETTINGS.search(markup or "")
    if not number or not settings or "JobListings" not in markup:
        raise ValueError("The page is not an ApplicantPro board.")
    try:
        params, _end = json.JSONDecoder().raw_decode(markup, settings.end())
    except ValueError as error:
        raise ValueError("The page is not an ApplicantPro board.") from error
    if not isinstance(params, dict):
        raise ValueError("The page is not an ApplicantPro board.")
    return number.group(1), params


def list_url(account: str, number: str, params: dict) -> str:
    return (f"https://{site_host(account)}/core/jobs/{number}?getParams="
            + quote(json.dumps(params, separators=(",", ":")), safe=""))


def _place(row: dict) -> str:
    city = plain(str(row.get("city") or ""))
    state = plain(str(row.get("abbreviation") or row.get("stateName") or ""))
    country = plain(str(row.get("iso3") or ""))
    parts = [part for part in (city, state) if part]
    if country and country.upper() not in ("USA", "US"):
        parts.append(country)
    return ", ".join(parts) or plain(str(row.get("jobLocation") or ""))


def listed(account: str, answer: Any) -> list[dict[str, str]]:
    """The postings a list answer holds. ValueError when it is not a list answer."""

    if not isinstance(answer, dict) or answer.get("success") is not True or not isinstance(answer.get("data"), dict):
        raise ValueError("ApplicantPro did not answer a job list.")
    jobs = answer["data"].get("jobs")
    if not isinstance(jobs, list):
        raise ValueError("ApplicantPro did not answer a job list.")
    host = site_host(account)
    rows: dict[str, dict[str, str]] = {}
    for job in jobs:
        if not isinstance(job, dict) or not str(job.get("id") or "").isdigit():
            continue
        title = plain(str(job.get("title") or ""))
        if not title:
            continue
        number = str(job["id"])
        rows.setdefault(number, {
            "id": number,
            "url": f"https://{host}/jobs/{number}",
            "title": title,
            "location": _place(job),
            "employment_type": plain(str(job.get("employmentType") or "")).lower().replace(" ", "-"),
        })
    return list(rows.values())


def board_name(markup: str) -> str | None:
    """The company a board page names: its career site name, or "Job Listings - <Company> Jobs"."""

    found = _SITE_NAME.search(markup or "")
    if found:
        try:
            name = plain(json.loads(f'"{found.group(1)}"'))
        except ValueError:
            name = ""
        if name:
            return name
    title = _LISTINGS.match(page_title(markup))
    return plain(title.group(1)) or None if title else None


def _read_list(http: httpx.Client, account: str) -> list[dict[str, str]]:
    page = request_with_retry(lambda: http.get(board_url(account)))
    page.raise_for_status()
    number, params = list_settings(page.text)
    answer = request_with_retry(lambda: http.get(list_url(account, number, params), headers={"Accept": "application/json"}))
    answer.raise_for_status()
    try:
        data = answer.json()
    except ValueError as error:
        raise ValueError("ApplicantPro did not answer a job list.") from error
    return listed(account, data)


def fetch_applicantpro_jobs(
    *,
    source_account: str,
    company_name: str,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> list[CanonicalJob]:
    """Read every posting on one ApplicantPro or iSolvedHire board."""

    store = store or ReadingStore()
    owns = client is None
    http = client or new_client()
    try:
        rows = _read_list(http, source_account)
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
        number, params = list_settings(get_text(board_url(account)) or "")
        return listed(account, json.loads(get_text(list_url(account, number, params)) or "null"))
    except ValueError:
        return []


__all__ = ["SOURCE", "board_name", "board_rows", "board_url", "fetch_applicantpro_jobs", "list_settings", "list_url",
           "listed", "site_host"]
