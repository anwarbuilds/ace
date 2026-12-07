"""FreeHire's Workday postings, read as copies (owner, 2026-12-07).

Workday's career sites have answered automated readers with a Cloudflare bot
check since 2026-11-16, and ACE stops all Workday reads at the first one. In
a stop ACE reads none of its Workday boards and cannot add a Workday
employer it has never registered, so those employers' new roles are missed.
The owner asked for them to be taken from a site that already holds them and
lets ACE read it: "we are not directly pulling from the workday ... we are
just pulling from that source". FreeHire (freehire.me), the open-source job
aggregator whose documented public API ACE already asks weekly for leads
(``discovery/freehire.py``), reads Workday career sites under its own name
from its own address (Workday is not among the providers it reaches through a
proxy or a disguise, ``discovery.freehire.BYPASSED``).

Every two hours ACE asks that API for US full-time postings on Workday in the
software, ML and data categories opened within the last fourteen days, a few
pages at about one request a second, after checking FreeHire's robots rules.
From each posting it builds the employer's own Workday link from FreeHire's
identifier (``<host>/<site>:/job/...``), never FreeHire's own go link (its
robots rules disallow ``/api/v1/go/``), and keeps the posting as a copy only
when:

* its title could pass the gate,
* ACE does not read that board directly now (registered, switched on and read
  within six hours, the rule Simplify's and zapply's copies use), and
* ACE does not already hold that requisition open from the board or as
  another list's copy.

So while Workday is stopped it fills the gap for every Workday employer, and
once Workday answers again the copies of boards ACE reads drop away by
themselves, while employers ACE has not registered keep theirs until the lead
check adds their boards.

A copy is judged on FreeHire's description and place, is never handed to the
employer-page check (ACE sends Workday no request for a copy) and never counts
as found on the employer's own board. FreeHire's terms: without a plan "the
API is for personal and non-commercial use: your own job search, research, or
a tool you run for yourself", which ACE is; nothing is passed on. A refusal
(401, 403, 405, 429, a challenge) raises like any board read, so the
scheduler's refusal backoff applies; a read that breaks off part way raises
too, so it closes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import re
import time
from urllib.parse import urlencode, urlsplit

import httpx

from backend.app.adapters.zapply import workday_requisitions
from backend.app.models.job import CanonicalJob

SOURCE = "freehire"

ACCOUNT = "workday"

HOST = "freehire.me"

API = f"https://{HOST}/api/v1/jobs/search"

ROBOTS_URL = f"https://{HOST}/robots.txt"

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

# The roles the gate could pass: the categories the weekly lead harvest asks for.
CATEGORIES = ",".join((
    "software_engineering", "backend", "frontend", "fullstack", "ml_ai", "ai_engineering",
    "data_engineering", "data_science", "solutions_engineering",
))

# Postings opened in the last fortnight: about 700 software postings on
# Workday (measured 2026-12-07: 356 in a week), so a read is a few pages.
OPEN_WITHIN_DAYS = 14

PAGE = 100

# More than this many postings means the read is not whole: what was read is
# kept and nothing is closed.
MAX_POSTINGS = 3_000

# FreeHire allows 300 requests a minute without a key; ACE asks about one a second.
PAUSE_SECONDS = 1.0

KEEP_SPARE = 20

TIMEOUT_SECONDS = 30.0

REFUSALS = frozenset({401, 403, 405, 429})

_WORKDAY_HOSTS = (".myworkdayjobs.com", ".myworkdaysite.com")


class FreehireRefused(RuntimeError):
    """FreeHire's robots rules or its answer said no: nothing is read this time."""


@dataclass(slots=True)
class CopyStats:
    requests: int = 0
    postings: int = 0
    unlinked: int = 0
    could_pass: int = 0
    read_directly: int = 0
    held: int = 0
    copies: int = 0
    complete: bool = True


def employer_link(external_id: str) -> str | None:
    """The employer's own Workday posting from FreeHire's identifier.

    ``earlywarning.wd5.myworkdayjobs.com/earlywarningcareers:/job/Chicago/Staff_REQ1``
    is ``https://earlywarning.wd5.myworkdayjobs.com/earlywarningcareers/job/Chicago/Staff_REQ1``.
    """

    head, separator, path = external_id.strip().partition(":")
    if not separator or not path.startswith("/job/") or any(c.isspace() for c in external_id.strip()):
        return None
    host, _, site = head.partition("/")
    host = host.lower()
    if not host.endswith(_WORKDAY_HOSTS) or not site or "?" in path or "#" in path:
        return None
    return f"https://{host}/{site}{path}"


def display_company(item: dict) -> str:
    """FreeHire's company name, or its slug in words when the name is a tenant slug."""

    name = " ".join(str(item.get("company") or "").split())
    if name and (name != name.lower() or " " in name):
        return name
    slug = str(item.get("company_slug") or name).strip()
    words = [part for part in re.split(r"[-_\s]+", slug) if part]
    return " ".join(word.capitalize() for word in words) or name


def _location(item: dict) -> str:
    place = " ".join(str(item.get("location") or "").split())
    countries = [str(country).lower() for country in item.get("countries") or []]
    if countries == ["us"]:
        if not place:
            place = "United States"
        elif "united states" not in place.lower() and not place.lower().endswith((", us", ", usa")):
            place = f"{place}, United States"
    remote = item.get("remote") is True or str(item.get("work_mode") or "").lower() == "remote"
    if remote and "remote" not in place.lower():
        place = f"{place} (Remote)" if place else "Remote"
    return place


def _posted_at(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _robots_allow(http: httpx.Client, url: str) -> bool:
    from backend.app.coverage.probing import robots_allows

    response = http.get(ROBOTS_URL, headers={"User-Agent": USER_AGENT})
    if response.status_code == 200:
        text: str | None = response.text
    elif 400 <= response.status_code < 500 and response.status_code not in REFUSALS:
        text = ""
    else:
        text = None
    return robots_allows(text, url, user_agent=USER_AGENT)


def _refused(response: httpx.Response) -> bool:
    return response.status_code in REFUSALS or bool(response.headers.get("cf-mitigated"))


def fetch_freehire_copies(
    *,
    could_pass: Callable[[str, str], bool],
    read_directly: Callable[[str], bool] | None = None,
    held: Callable[[dict[str, tuple[str, set[str]]]], set[str]] | None = None,
    names: Callable[[], dict[str, str]] | None = None,
    client: httpx.Client | None = None,
    pause: Callable[[float], None] = time.sleep,
    open_within_days: int = OPEN_WITHIN_DAYS,
) -> tuple[list[CanonicalJob], CopyStats]:
    """Read FreeHire's Workday postings once; return the copies to keep.

    ``held`` takes {FreeHire identifier: (board, requisitions)} and returns the
    identifiers whose posting ACE already holds open. ``names`` gives ACE's own
    name for a Workday board it holds, by board in lower case.
    """

    # Imported here: both modules reach the scheduler, which reaches this one.
    from backend.app.discovery.detector import detect_source_from_url
    from backend.app.verification.employer_page import _flatten

    stats = CopyStats()
    owns_client = client is None
    http = client if client is not None else httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False)
    board_names = names() if names is not None else {}
    kept: dict[str, tuple[CanonicalJob, str, set[str]]] = {}

    try:
        first = API + "?" + urlencode({"source": "workday"})
        if not _robots_allow(http, first):
            raise FreehireRefused("freehire's robots rules refuse ace")

        offset = 0
        while True:
            query = {
                "countries": "US", "employment_type": "full_time", "category": CATEGORIES,
                "open_within_days": str(open_within_days), "source": "workday",
                "limit": str(PAGE), "offset": str(offset),
            }
            response = http.get(
                API + "?" + urlencode(query),
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            stats.requests += 1
            if _refused(response):
                if response.status_code in REFUSALS:
                    response.raise_for_status()
                raise FreehireRefused(f"freehire answered {response.status_code} with a challenge")
            response.raise_for_status()
            body = response.json()
            meta = body.get("meta") or {}
            if meta.get("ignored_params"):
                # A filter FreeHire does not read would return its whole catalogue.
                raise ValueError(f"freehire ignored {meta.get('ignored_params')}")
            items = body.get("data") or []

            for item in items:
                if not isinstance(item, dict):
                    continue
                stats.postings += 1
                external_id = str(item.get("external_id") or "").strip()
                link = employer_link(external_id)
                detected = detect_source_from_url(link) if link else None
                if (
                    link is None
                    or detected is None
                    or str(getattr(detected.source_type, "value", detected.source_type)) != "workday"
                    or len(external_id) > 512
                ):
                    stats.unlinked += 1
                    continue
                board = detected.source_account
                title = " ".join(str(item.get("title") or "").split())
                company = board_names.get(board.lower()) or display_company(item)
                if not title or not company or not could_pass(title, company):
                    continue
                stats.could_pass += 1
                if read_directly is not None and read_directly(link):
                    stats.read_directly += 1
                    continue
                path = urlsplit(link).path
                requisitions = workday_requisitions(path)
                job = CanonicalJob(
                    source=SOURCE,
                    company=company,
                    external_id=external_id,
                    requisition_id=(sorted(requisitions)[0] if requisitions else None),
                    title=title[:500],
                    location=_location(item),
                    description=_flatten(str(item.get("description") or "")),
                    official_url=link,
                    posted_at=_posted_at(item.get("posted_at")),
                    employment_type="full-time",
                )
                kept[external_id] = (job, board, requisitions)

            total = int(meta.get("total") or 0)
            offset += PAGE
            if not items or offset >= total:
                break
            if offset >= MAX_POSTINGS:
                stats.complete = False
                break
            remaining = response.headers.get("x-ratelimit-remaining")
            if remaining is not None and remaining.isdigit() and int(remaining) < KEEP_SPARE:
                reset = response.headers.get("x-ratelimit-reset") or "60"
                pause(float(reset) if reset.isdigit() else 60.0)
            else:
                pause(PAUSE_SECONDS)
    finally:
        if owns_client:
            http.close()

    already = (
        held({key: (board, requisitions) for key, (_job, board, requisitions) in kept.items()})
        if held is not None and kept
        else set()
    )
    stats.held = len(already & kept.keys())
    copies = [job for key, (job, _board, _requisitions) in kept.items() if key not in already]
    stats.copies = len(copies)
    return copies, stats


__all__ = [
    "ACCOUNT",
    "API",
    "HOST",
    "SOURCE",
    "CopyStats",
    "FreehireRefused",
    "display_company",
    "employer_link",
    "fetch_freehire_copies",
]
