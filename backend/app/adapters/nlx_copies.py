"""NLx's newest software postings, read as copies (owner, 2026-12-12).

Workday's career sites have answered ACE with a Cloudflare bot check since
2026-11-16, and ACE stops all Workday reads at the first one, so for days at a
time ACE sees no new posting on any Workday board. The US National Labor
Exchange (usnlx.com), the public job bank state workforce agencies and
DirectEmployers run, lists large employers' postings, Workday employers
among them, a few minutes after each is posted (measured 2026-12-13: Capital
One's new Workday postings 2 to 5 minutes after the employer's date). The
owner: "Yes, build it and release", with each copy linked through NLx's own
job page until ACE finds the employer's own posting.

Every hour ACE asks NLx's public search, the one its own site uses
(``prod-search-api.jobsyn.org``, ``X-Origin: usnlx.com`` as the site itself
sends), for US postings whose title names a software, ML or data role, newest
day first, after checking that host's robots rules. NLx orders a day's
postings at random within the day (its ``salted_date``), so a new posting can
land anywhere in today's block: each hourly read takes the whole of today's
block, and the day before while the day is under two hours old, and closes
nothing. Once a day the read reaches back three days and is whole, so copies
whose posting NLx no longer shows, or that ACE now holds itself, are closed.

A posting is kept as a copy only when:

* it is in the United States and its title could pass the gate,
* ACE does not read that employer's own board now (an enabled board of the
  same company read within six hours, the rule FreeHire's copies use), and
* ACE does not already hold it open (the same company and the same
  requisition, or the same title when NLx gives no requisition).

One role listed in several places is one copy, its places joined. The copy's
link is NLx's job page (``https://usnlx.com/<guid>/job/``), which sends the
owner on to the employer; ACE never opens it. A copy is judged on NLx's
description and place, never handed to the employer-page check and never
counted as found on the employer's own board. NLx's terms forbid harvesting
job seekers' details, which ACE never touches; nothing is passed on. A
refusal (401, 403, 405, 429, a challenge) raises like any board read, so the
scheduler's refusal backoff applies; a read that breaks off part way raises
too, so it closes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import re
import time
from urllib.parse import urlencode

import httpx

from backend.app.coverage.benchmark import company_keys as _benchmark_keys
from backend.app.models.job import CanonicalJob

SOURCE = "nlx"

ACCOUNT = "usnlx.com"

HOST = "prod-search-api.jobsyn.org"

API = f"https://{HOST}/api/v1/solr/search"

ROBOTS_URL = f"https://{HOST}/robots.txt"

# The job bank whose catalogue the search answers for: NLx's own site sends
# its host name in this header.
SITE = "usnlx.com"

JOB_PAGE = "https://usnlx.com/{guid}/job/"

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

# Titles naming the gate's role families. A title search (``title:``) keeps
# out postings that only mention a software engineer in their description.
# The search includes the approved data families too: the gate cannot
# judge a Data Scientist or Analytics Engineer the search never returns.
TITLE_PHRASES = (
    "software engineer", "software developer", "software development engineer",
    "full stack", "fullstack", "machine learning", "ai engineer", "data engineer",
    "backend engineer", "back end engineer", "frontend engineer", "front end engineer",
    "forward deployed", "application developer", "applications engineer", "web developer",
    "platform engineer",
    "data scientist", "data science", "decision scientist", "applied scientist",
    "analytics engineer", "etl developer",
)

QUERY = " OR ".join(f'title:"{phrase}"' for phrase in TITLE_PHRASES)

LOCATION = "United States"

# NLx answers fifteen postings a page whatever is asked.
PAGE_SIZE = 15

# An hourly read reaches back to the day this many hours ago, so the last
# hour of a day is read again after midnight.
QUICK_HOURS = 2

# The daily whole read: today and the two days before.
WINDOW_DAYS = 3

# Past this many pages a read is not whole: what was read is kept and nothing
# is closed. A day is about 75 pages (2026-12-13).
QUICK_MAX_PAGES = 200

FULL_MAX_PAGES = 500

PAUSE_SECONDS = 1.0

TIMEOUT_SECONDS = 40.0

# A slow search is asked again, at most twice: on 2026-12-13 one newest-first
# request timed out and the same request answered in half a second three
# seconds later, and ACE's first read from the server got a 504 from NLx's
# gateway after ten seconds. A server error is NLx's own trouble, not a
# refusal; a refusal is never asked again.
RETRY_PAUSES = (5.0, 15.0)

RETRY_STATUSES = frozenset({500, 502, 503, 504})

REFUSALS = frozenset({401, 403, 405, 429})

PLACES_SHOWN = 3

_GUID = re.compile(r"[0-9A-Fa-f]{32}")

# Trailing words a company drops in one place and keeps in another, beyond
# the benchmark's: NLx writes "Palantir Technologies" and "Cisco Systems, Inc.".
_MORE_TAIL_WORDS = frozenset({"technologies", "technology", "corporation", "company", "group", "incorporated"})

_SPACES = re.compile(r"\s+")


class NlxRefused(RuntimeError):
    """NLx's robots rules or its answer said no: nothing is read this time."""


@dataclass(slots=True)
class CopyStats:
    requests: int = 0
    retries: int = 0
    pages: int = 0
    postings: int = 0
    abroad: int = 0
    unlinked: int = 0
    could_pass: int = 0
    read_directly: int = 0
    held: int = 0
    copies: int = 0
    full: bool = False
    complete: bool = False
    oldest_day: str = ""


def company_keys(name: str | None) -> set[str]:
    """The forms one company may be written in, for matching NLx's names to ACE's."""

    keys = set(_benchmark_keys(name))
    for key in list(keys):
        words = key.split()
        while len(words) > 1 and words[-1] in _MORE_TAIL_WORDS:
            words = words[:-1]
            keys |= _benchmark_keys(" ".join(words))
    return keys


def same_company(left: str | None, right: str | None) -> bool:
    return bool(company_keys(left) & company_keys(right))


def job_page(guid: str) -> str | None:
    """NLx's own page for a posting, which links on to the employer."""

    guid = (guid or "").strip()
    if not _GUID.fullmatch(guid):
        return None
    return JOB_PAGE.format(guid=guid.upper())


def _day(value: object) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _in_us(item: dict) -> bool:
    return (
        str(item.get("country_short_exact") or "").upper() == "USA"
        or str(item.get("country_exact") or "").lower() == "united states"
    )


def _places(places: list[str]) -> str:
    shown = places[:PLACES_SHOWN]
    text = "; ".join(shown) or LOCATION
    if len(places) > PLACES_SHOWN:
        text += f" and {len(places) - PLACES_SHOWN} more"
    if "united states" not in text.lower():
        text += ", United States"
    return text


def _robots_allow(http: httpx.Client, url: str) -> bool:
    from backend.app.coverage.probing import robots_allows

    response = http.get(ROBOTS_URL, headers={"User-Agent": USER_AGENT})
    if response.status_code == 200:
        text: str | None = response.text
    elif 400 <= response.status_code < 500 and response.status_code not in REFUSALS:
        # No rules (2026-12-13: 404), so nothing is refused (RFC 9309).
        text = ""
    else:
        text = None
    return robots_allows(text, url, user_agent=USER_AGENT)


def _refused(response: httpx.Response) -> bool:
    return response.status_code in REFUSALS or bool(response.headers.get("cf-mitigated"))


@dataclass(slots=True)
class _Kept:
    job: dict
    places: list[str] = field(default_factory=list)


def fetch_nlx_copies(
    *,
    could_pass: Callable[[str, str], bool],
    full: bool,
    now: datetime,
    read_directly: Callable[[str], bool] | None = None,
    held: Callable[[dict[str, tuple[str, str, str]]], set[str]] | None = None,
    ace_name: Callable[[str], str | None] | None = None,
    client: httpx.Client | None = None,
    pause: Callable[[float], None] = time.sleep,
) -> tuple[list[CanonicalJob], CopyStats]:
    """Read NLx's newest postings once; return the copies to keep.

    ``full`` reads the last three days whole (and closes what they lack);
    otherwise today's postings, closing nothing. ``read_directly`` takes NLx's
    company name. ``held`` takes {copy identifier: (company, requisition,
    title)} and returns the identifiers ACE already holds open. ``ace_name``
    gives ACE's own name for a company it has a board for.
    """

    # Imported here: it reaches the scheduler, which reaches this module.
    from backend.app.verification.employer_page import _flatten

    stats = CopyStats(full=full)
    owns_client = client is None
    http = client if client is not None else httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False)
    moment = now.astimezone(timezone.utc)
    first_day = (
        moment.date() - timedelta(days=WINDOW_DAYS - 1)
        if full
        else (moment - timedelta(hours=QUICK_HOURS)).date()
    )
    max_pages = FULL_MAX_PAGES if full else QUICK_MAX_PAGES
    kept: dict[str, _Kept] = {}
    direct: dict[str, bool] = {}
    reached_end = False

    def ask(page: int) -> httpx.Response:
        url = API + "?" + urlencode({"q": QUERY, "location": LOCATION, "sort": "date", "page": str(page)})
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json", "X-Origin": SITE}
        for wait in (*RETRY_PAUSES, None):
            stats.requests += 1
            try:
                response = http.get(url, headers=headers)
            except httpx.TimeoutException:
                if wait is None:
                    raise
            else:
                if response.status_code not in RETRY_STATUSES or wait is None:
                    return response
            stats.retries += 1
            pause(wait)
        raise AssertionError("unreachable")

    try:
        first = API + "?" + urlencode({"q": QUERY})
        if not _robots_allow(http, first):
            raise NlxRefused("nlx's robots rules refuse ace")

        page = 1
        while True:
            response = ask(page)
            if _refused(response):
                if response.status_code in REFUSALS:
                    response.raise_for_status()
                raise NlxRefused(f"nlx answered {response.status_code} with a challenge")
            response.raise_for_status()
            body = response.json()
            meta = body.get("meta") or {}
            pagination = body.get("pagination") or {}
            if (meta.get("sort") or {}).get("active") != "date":
                # Any other order would make the day boundary meaningless.
                raise ValueError(f"nlx did not sort by date: {meta.get('sort')}")
            try:
                answered_page = int(float(pagination.get("page")))
            except (TypeError, ValueError):
                answered_page = -1
            if answered_page != page:
                raise ValueError(f"nlx answered page {pagination.get('page')!r} for page {page}")
            stats.pages += 1
            items = body.get("jobs") or []

            for item in items:
                if not isinstance(item, dict):
                    continue
                day = _day(item.get("salted_date"))
                if day is None:
                    continue
                if day < first_day:
                    reached_end = True
                    break
                stats.postings += 1
                stats.oldest_day = day.isoformat()
                if not _in_us(item):
                    stats.abroad += 1
                    continue
                link = job_page(str(item.get("guid") or ""))
                title = _SPACES.sub(" ", str(item.get("title_exact") or "")).strip()
                company = _SPACES.sub(" ", str(item.get("company_exact") or "")).strip()
                if link is None or not title or not company:
                    stats.unlinked += 1
                    continue
                requisition = _SPACES.sub("", str(item.get("reqid") or ""))[:200]
                employer = str(item.get("buid") or "").strip()
                key = (
                    f"{employer}:{requisition}"
                    if employer and requisition
                    else f"guid:{link.rsplit('/', 3)[-3]}"
                )[:512]
                place = _SPACES.sub(" ", str(item.get("location_exact") or "")).strip()
                if key in kept:
                    if place and place not in kept[key].places:
                        kept[key].places.append(place)
                    continue
                name = (ace_name(company) if ace_name is not None else None) or company
                if not could_pass(title, name):
                    continue
                stats.could_pass += 1
                if read_directly is not None:
                    if company not in direct:
                        direct[company] = read_directly(company)
                    if direct[company]:
                        stats.read_directly += 1
                        continue
                kept[key] = _Kept(
                    job={
                        "company": name,
                        "requisition_id": requisition or None,
                        "title": title[:500],
                        "description": _flatten(str(item.get("description") or "")),
                        "official_url": link,
                        "posted_at": _moment(item.get("date_new")),
                    },
                    places=[place] if place else [],
                )

            if reached_end or not items or pagination.get("has_more_pages") is False:
                reached_end = True
                break
            if page >= max_pages:
                break
            page += 1
            pause(PAUSE_SECONDS)
    finally:
        if owns_client:
            http.close()

    stats.complete = full and reached_end
    already = (
        held({key: (entry.job["company"], entry.job["requisition_id"] or "", entry.job["title"])
              for key, entry in kept.items()})
        if held is not None and kept
        else set()
    )
    stats.held = len(already & kept.keys())
    copies = [
        CanonicalJob(source=SOURCE, external_id=key, location=_places(entry.places), **entry.job)
        for key, entry in kept.items()
        if key not in already
    ]
    stats.copies = len(copies)
    return copies, stats


__all__ = [
    "ACCOUNT",
    "API",
    "HOST",
    "QUERY",
    "SOURCE",
    "CopyStats",
    "NlxRefused",
    "company_keys",
    "fetch_nlx_copies",
    "job_page",
    "same_company",
]
