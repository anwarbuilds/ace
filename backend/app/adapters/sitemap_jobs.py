"""Careers sites that list every posting in a sitemap and describe each
posting's own page with schema.org JobPosting.

Meta, Intuit, Arm and Synopsys were on ACE's list of top employers with
no board ACE could read. Their careers searches are closed to it --
Meta's loads through a token-guarded GraphQL call, and Intuit's, Arm's
and Synopsys's Radancy sites disallow ``/search-jobs/`` in robots.txt --
but each publishes a sitemap of every open posting, which robots.txt
names or leaves open, and each posting's own page carries a JobPosting
in JSON-LD: title, places, the day it was posted, the whole description.
That is what this reads.

- Meta: ``www.metacareers.com/jobsearch/sitemap.xml``, the sitemap its
  robots.txt names, about 1,100 postings at ``/profile/job_details/<id>/``.
  The sitemap carries no titles, so every posting's page is read --
  once, and again after a month -- at most ``MAX_READS_PER_POLL`` a poll,
  so the first pass spreads over a few hours.
- Radancy (Intuit, Arm, Synopsys): ``/sitemap.xml``, with postings at
  ``/job/<city>/<title>/<org>/<id>``. The title in the address decides
  whether the page is worth reading at all, as it does for every board
  that lists before it describes.
- Phenom (Mastercard, U.S. Bank, HPE, Adobe, State Street; 2026-11-19, so
  Workday employers are read on their own sites while Workday refuses
  ACE): the board is named ``<host>/<country>/<language>``, for example
  ``careers.example.com/us/en``; robots.txt names its sitemap index at
  ``/us/en/sitemap_index.xml``, whose sitemaps list postings at
  ``/us/en/job/<id>/<title>``, each page with a JobPosting.

- Any other employer's own careers site (2026-12-04, Workday employers'
  own sites while Workday bot-checks ACE; DIS-19): when the site's
  ``/sitemap.xml`` lists no Radancy postings, the sitemaps its robots.txt
  names on the site itself are read, and a posting is any address there
  with a ``job`` or ``jobs`` segment and an identifier (``/<title>/job/<id>``,
  ``/en/jobs/<id>/<title>/``, ``/job/<id>/<title>/``, ``/job/<title>/<place>/<id>/``
  and the like). A posting listed in several languages is read in English.
  Robots rules are kept for every sitemap and posting; a page without a
  JobPosting gives nothing.

A sitemap index is read whole: every sitemap it names, or the read fails,
because a posting missing from an unread part must never be closed.

The sitemap is the whole board, so a read is complete: a posting that
leaves it is closed. A posting not yet read is left out rather than
guessed at; it was never stored, so leaving it out closes nothing.

Each reading is kept in the shared reading store under the posting's
address plus ``#jobposting``, so it never stands in for the employer-page
reading a feed posting at the same address might need.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import (
    datetime,
    timedelta,
    timezone,
)
from typing import Any

import httpx

from backend.app.adapters.html_text import (
    unescape_fully,
)
from backend.app.adapters.retry import (
    request_with_retry,
)
from backend.app.models.job import (
    CanonicalJob,
    JobList,
)
from backend.app.verification.employer_page import (
    READ,
    UNREACHABLE,
    Reading,
    ReadingStore,
)


LOGGER = logging.getLogger(
    "ace.adapters.sitemap_jobs",
)

SOURCE = "jobposting_sitemap"

# A courtesy limit on somebody else's site.
MAX_READS_PER_POLL = 120

PAUSE_SECONDS = 1.0

# Requirements rarely change once posted, and a posting that closes
# leaves the sitemap.
REREAD_AFTER = timedelta(
    days=30,
)

# A page that could not be read is tried again sooner.
RETRY_AFTER = timedelta(
    days=1,
)

TIMEOUT_SECONDS = 30.0

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)

READING_SUFFIX = "#jobposting"

_URL_ENTRY = re.compile(
    r"<url>(.*?)</url>",
    re.DOTALL,
)

_LOC = re.compile(
    r"<loc>\s*([^<\s]+)\s*</loc>",
)

_JSON_LD = re.compile(
    r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)

_TAG = re.compile(
    r"<[^>]+>",
)

_BLANK_LINES = re.compile(
    r"\n\s*\n+",
)


@dataclass(frozen=True)
class Site:
    """Where one site keeps its sitemap and its postings."""

    sitemap: str

    # Matches a posting's address; group "id" is its identifier, and
    # "slug" and "city", where present, its title and place.
    posting: re.Pattern

    titled: bool

    # Where the page itself carries the whole description, when its
    # JobPosting holds only a teaser: the class of that block's <div>.
    body_class: str | None = None

    # Added to a posting's address to read the view that carries its
    # JobPosting (iCIMS: "?in_iframe=1"; its plain page wraps that view).
    page_query: str = ""

    # Matches a posting's address when ``posting`` cannot (an own site's
    # many layouts): the same groups, plus "rank" (lower is preferred
    # when one posting is listed in several languages).
    matcher: Callable[[str], dict | None] | None = None

    # The Radancy default may fall back to an own site's layout.
    own_site_fallback: bool = False


# A stored reading taken from the page's own block says so, so a reading
# taken before a site's block was known is read again.
FULL_TEXT_KEY = "aceFullText"


# A Phenom board: "<host>/<country>/<language>" or "<host>/global/<language>".
_PHENOM_ACCOUNT = re.compile(
    r"^(?P<host>[a-z0-9.-]+)/(?P<prefix>[a-z]{2}/[a-z]{2}|global/[a-z]{2})$"
)

# At most this many sitemaps from one index; more is read as incomplete.
MAX_INDEX_SITEMAPS = 25


def site_for(
    host: str,
) -> Site:
    """The layout of one careers site, by its host (a Phenom board by its
    host and locale)."""

    host = host.strip().strip("/").lower()

    phenom = _PHENOM_ACCOUNT.match(
        host
    )

    if phenom is not None:
        name = phenom.group("host")
        prefix = phenom.group("prefix")

        return Site(
            sitemap=f"https://{name}/{prefix}/sitemap_index.xml",
            posting=re.compile(
                rf"^https://{re.escape(name)}/{re.escape(prefix)}/job/"
                r"(?P<id>[^/?#]+)/(?P<slug>[^/?#]+)/?$",
                re.IGNORECASE,
            ),
            titled=True,
        )

    # iCIMS (DIS-09): "careers-<company>.icims.com/sitemap.xml" lists every
    # posting at "/jobs/<id>/<title>/job", each page with a JobPosting.
    # robots.txt disallows only referral, login and candidate paths.
    if host.endswith(".icims.com"):
        return Site(
            sitemap=f"https://{host}/sitemap.xml",
            posting=re.compile(
                rf"^https://{re.escape(host)}/jobs/"
                r"(?P<id>\d+)/(?P<slug>[^/?#]+)/job/?$",
                re.IGNORECASE,
            ),
            titled=True,
            page_query="?in_iframe=1",
        )

    if host.endswith("metacareers.com"):
        return Site(
            sitemap=f"https://{host}/jobsearch/sitemap.xml",
            posting=re.compile(
                rf"^https://{re.escape(host)}/profile/job_details/"
                r"(?P<id>\d+)/?$"
            ),
            titled=False,
        )

    # Dassault Systemes: robots.txt names /sitemap/sitemap.xml, whose
    # careers part lists every posting at "/careers/jobs/<title>-<id>".
    # Added 2026-11-12 after a San Diego new grad role went unseen.
    if host.endswith("3ds.com"):
        return Site(
            sitemap=f"https://{host}/sitemap/sitemap-careers.xml",
            posting=re.compile(
                rf"^https://{re.escape(host)}/careers/jobs/"
                r"(?P<slug>[^/?#]+)-(?P<id>\d+)/?$"
            ),
            titled=True,
            # Its JobPosting description stops after about 240
            # characters; the page holds the whole text, qualifications
            # and years of experience included.
            body_class="ds-job-wrapper__desc",
        )

    # Radancy: "/job/<city>/<title>/<org id>/<job id>", on some sites
    # after a language, "/en/job/..." (Moody's, L3Harris). A site with no
    # Radancy posting is read as an own careers site (own_site_for).
    return Site(
        sitemap=f"https://{host}/sitemap.xml",
        posting=re.compile(
            rf"^https://{re.escape(host)}/"
            r"(?:[a-z]{2}(?:-[a-z]{2})?/)?"
            r"job/(?P<city>[^/]+)/"
            r"(?P<slug>[^/]+)/\d+/(?P<id>\d+)/?$"
        ),
        titled=True,
        own_site_fallback=True,
    )


# An own careers site (DIS-19): a segment that says "here is a posting".
_JOB_WORDS = frozenset(
    {"job", "jobs", "job-detail", "jobdetail", "jobdetails", "position", "positions", "opening", "openings",
     "vacancy", "vacancies"}
)

_LOCALE = re.compile(r"^(?:[a-z]{2}(?:[-_][a-z]{2})?|global)$", re.IGNORECASE)

_ENGLISH = frozenset({"en", "en-us", "en_us", "us", "en-gb", "global"})

_ID_TOKEN = re.compile(r"^(?=.*\d)(?:[A-Za-z]{1,6}[-_])?[A-Za-z0-9]{3,}$")

_TRAILING_NUMBER = re.compile(r"^(?P<slug>[a-z][a-z0-9-]*[a-z])-(?P<id>\d{3,})$", re.IGNORECASE)

_LEADING_NUMBER = re.compile(r"^(?P<id>\d{3,})-(?P<slug>[a-z][a-z0-9-]*)$", re.IGNORECASE)

# Own careers sites whose JobPosting holds only a teaser: the class of the
# page's block with the whole description.
_OWN_SITE_BODY = {
    "careers.homedepot.com": "post-content",
}


def own_site_matcher(
    host: str,
) -> Callable[[str], dict | None]:
    """A posting address on one own careers site, read from its shape."""

    from urllib.parse import urlsplit

    def match(url: str) -> dict | None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.query or parts.netloc.lower() != host:
            return None
        segments = [segment for segment in parts.path.split("/") if segment]
        if not any(segment.lower() in _JOB_WORDS for segment in segments):
            return None
        rank = 0
        while segments and _LOCALE.match(segments[0]) and segments[0].lower() not in _JOB_WORDS:
            if segments[0].lower() not in _ENGLISH:
                rank = 1
            segments = segments[1:]
        rest = [segment for segment in segments if segment.lower() not in _JOB_WORDS]
        if not rest or len(rest) > 3:
            return None
        external_id = slug = id_segment = ""
        # An identifier is one token ("R-97901", "j00180591", "6950673"),
        # never a title that holds a number ("...-starting-at-15-00-an-hour").
        for segment in reversed(rest):
            if _ID_TOKEN.match(segment):
                external_id = id_segment = segment
                break
        else:
            for segment in reversed(rest):
                for pattern in (_TRAILING_NUMBER, _LEADING_NUMBER):
                    found = pattern.match(segment)
                    if found:
                        external_id, slug = found.group("id"), found.group("slug")
                        id_segment = segment
                        break
                if external_id:
                    break
        if not external_id:
            return None
        if not slug:
            words = [
                segment
                for segment in rest
                if segment != id_segment and "-" in segment and any(ch.isalpha() for ch in segment)
            ]
            slug = max(words, key=len) if words else ""
        city = next((segment for segment in rest if segment not in (id_segment, slug) and "-" in segment), "")
        return {"id": external_id, "slug": slug, "city": city, "rank": rank}

    return match


def own_site_for(
    host: str,
    sitemap: str,
) -> Site:
    """An own careers site's layout, reading one of its sitemaps."""

    return Site(
        sitemap=sitemap,
        posting=re.compile(r"(?!)"),
        titled=True,
        body_class=_OWN_SITE_BODY.get(host),
        matcher=own_site_matcher(host),
    )


@dataclass(frozen=True)
class Listed:
    """One posting as the sitemap names it."""

    url: str

    external_id: str

    title: str

    city: str

    # Lower is preferred when one posting is listed in several languages.
    rank: int = 0


def _words(
    slug: str,
) -> str:
    # Addresses carry "%26" for "&" and the like.
    from urllib.parse import unquote

    return " ".join(
        part.capitalize()
        for part in unquote(slug).replace("_", "-").split("-")
        if part
    )


def parse_sitemap(
    markup: str,
    site: Site,
) -> list[Listed]:
    """Every posting a sitemap lists."""

    listed: list[Listed] = []
    seen: dict[str, tuple[int, int]] = {}

    for entry in _URL_ENTRY.findall(markup) or [markup]:
        for url in _LOC.findall(entry):
            url = unescape_fully(url).strip()

            if site.matcher is not None:
                groups = site.matcher(url)
            else:
                found = site.posting.match(url)
                groups = found.groupdict() if found is not None else None

            if groups is None:
                continue

            external_id = groups["id"]
            rank = int(groups.get("rank") or 0)
            one = Listed(
                url=url,
                external_id=external_id,
                title=_words(groups.get("slug") or ""),
                city=_words(groups.get("city") or ""),
                rank=rank,
            )

            if external_id in seen:
                # The same posting in another language: English wins.
                earlier_rank, position = seen[external_id]
                if rank < earlier_rank:
                    listed[position] = one
                    seen[external_id] = (rank, position)
                continue

            seen[external_id] = (rank, len(listed))
            listed.append(one)

    return listed


def _text(
    value: object,
) -> str:
    if isinstance(value, list):
        value = "\n".join(
            str(item)
            for item in value
        )

    if not value:
        return ""

    flattened = _TAG.sub(
        "\n",
        unescape_fully(
            str(value)
        ),
    )

    return _BLANK_LINES.sub(
        "\n",
        "\n".join(
            " ".join(line.split())
            for line in flattened.split("\n")
        ),
    ).strip()


def _postings_in(
    value: Any,
) -> list[dict]:
    if isinstance(value, list):
        return [
            found
            for item in value
            for found in _postings_in(item)
        ]

    if isinstance(value, dict):
        kind = value.get("@type")

        if kind == "JobPosting" or (
            isinstance(kind, list) and "JobPosting" in kind
        ):
            return [value]

        return _postings_in(
            value.get("@graph")
        )

    return []


def parse_posting_page(
    markup: str,
) -> dict | None:
    """The JobPosting a page describes itself with, or None."""

    for block in _JSON_LD.findall(
        markup
    ):
        try:
            data = json.loads(
                block.strip()
            )
        except ValueError:
            continue

        postings = _postings_in(
            data
        )

        if postings:
            return postings[0]

    return None


_DIV = re.compile(
    r"<(/?)div\b",
    re.IGNORECASE,
)


def page_block(
    markup: str,
    css_class: str,
) -> str | None:
    """The whole <div> with exactly this class, or None."""

    opening = re.search(
        r"<div\b[^>]*\bclass=[\"']" + re.escape(css_class) + r"[\"'][^>]*>",
        markup,
    )

    if opening is None:
        return None

    depth = 0

    for found in _DIV.finditer(markup, opening.start()):
        depth += -1 if found.group(1) else 1

        if depth == 0:
            return markup[opening.start():found.end()]

    return None


def with_page_text(
    posting: dict,
    markup: str,
    site: Site,
) -> dict:
    """The posting, with the page's own description when it says more."""

    if not site.body_class:
        return posting

    block = page_block(markup, site.body_class)

    if block is None or len(_text(block)) <= len(_text(posting.get("description"))):
        return posting

    return {
        **posting,
        "description": block,
        FULL_TEXT_KEY: True,
    }


def _name(
    value: object,
) -> str:
    if isinstance(value, dict):
        value = value.get("name")

    return " ".join(
        str(value or "").split()
    )


def _places(
    posting: dict,
) -> list[str]:
    located = posting.get("jobLocation") or []

    if isinstance(located, dict):
        located = [located]

    places: list[str] = []

    for place in located:
        if not isinstance(place, dict):
            continue

        address = place.get("address") or {}

        if isinstance(address, list):
            address = address[0] if address else {}

        parts: list[str] = []

        for part in (
            address.get("addressLocality"),
            address.get("addressRegion"),
            _name(address.get("addressCountry")),
        ):
            text = " ".join(
                str(part or "").split()
            )

            if text and text not in parts:
                parts.append(
                    text
                )

        place_text = ", ".join(parts) or _name(place)

        if place_text and place_text not in places:
            places.append(
                place_text
            )

    if str(posting.get("jobLocationType") or "").upper() == "TELECOMMUTE":
        required = posting.get("applicantLocationRequirements") or []

        if isinstance(required, dict):
            required = [required]

        countries = [
            _name(country)
            for country in required
            if _name(country)
        ]

        places.append(
            "Remote - " + (", ".join(countries) if countries else "anywhere")
        )

    return places


def _posted(
    value: object,
) -> datetime | None:
    text = str(value or "").strip()

    if not text:
        return None

    try:
        moment = datetime.fromisoformat(
            text.replace("Z", "+00:00")
        )
    except ValueError:
        return None

    if moment.tzinfo is None:
        moment = moment.replace(
            tzinfo=timezone.utc,
        )

    return moment


def canonical_job(
    posting: dict,
    listed: Listed,
    *,
    company_name: str,
) -> CanonicalJob | None:
    """One posting's JobPosting as a CanonicalJob."""

    title = " ".join(
        unescape_fully(
            str(posting.get("title") or "")
        ).split()
    ) or listed.title

    if not title:
        return None

    description = "\n\n".join(
        part
        for part in (
            _text(posting.get("description")),
            _text(posting.get("responsibilities")),
            _text(posting.get("qualifications")),
            _text(posting.get("experienceRequirements")),
        )
        if part
    )

    employment = posting.get("employmentType")

    if isinstance(employment, list):
        employment = ", ".join(
            str(item)
            for item in employment
        )

    return CanonicalJob(
        source=SOURCE,
        company=company_name,
        external_id=listed.external_id,
        requisition_id=listed.external_id,
        title=title,
        location="; ".join(_places(posting)) or listed.city or "Unknown",
        description=description,
        official_url=listed.url,
        posted_at=_posted(
            posting.get("datePosted")
        ),
        employment_type=(
            str(employment or "").strip().lower() or None
        ),
        # Discovery-only: the employer the page names, for the identity check
        # before an own careers site is added (DIS-19).
        hiring_organizations=_hiring(posting),
    )


def _hiring(posting: dict) -> tuple[str, ...]:
    found = posting.get("hiringOrganization")
    found = found if isinstance(found, list) else [found]
    names = []
    for item in found:
        name = item.get("name") if isinstance(item, dict) else item if isinstance(item, str) else None
        name = " ".join(unescape_fully(str(name or "")).split())
        if name and name not in names:
            names.append(name)
    return tuple(names)


def _due(
    reading: Reading,
    checked_at: datetime,
    moment: datetime,
    site: Site | None = None,
) -> bool:
    age = moment - checked_at

    if (
        site is not None
        and site.body_class
        and reading.status == READ
        and FULL_TEXT_KEY not in (reading.description or "")
    ):
        return True

    return age >= (
        REREAD_AFTER
        if reading.status == READ
        else RETRY_AFTER
    )


def _listed_in(
    http: httpx.Client,
    markup: str,
    site: Site,
    host: str,
) -> list[Listed]:
    """The postings a sitemap lists, or, for a sitemap index, every sitemap it
    names on the same site: all of them, or the read fails."""

    if "<sitemapindex" not in markup[:4000].lower():
        return parse_sitemap(
            markup,
            site,
        )

    own = site.sitemap.split("/", 3)[2]

    parts = [
        unescape_fully(url).strip()
        for url in _LOC.findall(markup)
    ]

    parts = [
        url
        for url in parts
        if url.split("/", 3)[2:3] == [own]
    ]

    if not parts or len(parts) > MAX_INDEX_SITEMAPS:
        raise ValueError(
            f"{host}'s sitemap index names {len(parts)} sitemaps on its own site."
        )

    listed: list[Listed] = []

    seen: dict[str, int] = {}

    for url in parts:
        response = request_with_retry(
            lambda url=url: http.get(
                url
            )
        )

        response.raise_for_status()

        for entry in parse_sitemap(
            response.text,
            site,
        ):
            position = seen.get(entry.external_id)

            if position is None:
                seen[entry.external_id] = len(listed)

                listed.append(
                    entry
                )

            elif entry.rank < listed[position].rank:
                # The same posting in English, in a later part.
                listed[position] = entry

    return listed


# At most this many sitemaps named by an own site's robots.txt are read.
MAX_NAMED_SITEMAPS = 3


def _robots_rules(
    http: httpx.Client,
    host: str,
):
    """The site's robots rules and the sitemaps it names on the site itself."""

    from urllib.robotparser import RobotFileParser

    rules = RobotFileParser()
    named: list[str] = []
    response = request_with_retry(
        lambda: http.get(
            f"https://{host}/robots.txt"
        )
    )
    if response.status_code in (401, 403, 429):
        response.raise_for_status()
    if response.status_code == 200:
        lines = response.text.splitlines()
        rules.parse(lines)
        for line in lines:
            if line.lower().startswith("sitemap:"):
                url = line.split(":", 1)[1].strip()
                if url.split("/", 3)[2:3] == [host] and url not in named:
                    named.append(url)
    else:
        rules.parse([])
    # Sitemaps that name jobs first.
    named.sort(key=lambda url: "job" not in url.lower())
    return rules, named


def _read_listing(
    http: httpx.Client,
    site: Site,
    host: str,
) -> tuple[list[Listed], Site]:
    """The postings the site lists, and the layout they were read with."""

    response = request_with_retry(
        lambda: http.get(
            site.sitemap
        )
    )

    if not site.own_site_fallback:
        response.raise_for_status()
        return _listed_in(http, response.text, site, host), site

    if response.status_code == 200:
        listed = _listed_in(http, response.text, site, host)
        if listed:
            return listed, site

    # An own careers site: the sitemaps its robots.txt names, within its rules.
    rules, named = _robots_rules(http, host)
    listed: list[Listed] = []
    held: set[str] = set()
    own: Site | None = None
    for url in (named or [site.sitemap])[:MAX_NAMED_SITEMAPS]:
        if not rules.can_fetch(USER_AGENT, url):
            continue
        if url == site.sitemap:
            markup = response
        else:
            markup = request_with_retry(lambda url=url: http.get(url))
        if markup.status_code != 200:
            continue
        own = own_site_for(host, url)
        for entry in _listed_in(http, markup.text, own, host):
            if entry.external_id not in held and rules.can_fetch(USER_AGENT, entry.url):
                held.add(entry.external_id)
                listed.append(entry)
    if own is None:
        response.raise_for_status()
        return [], site
    return listed, own


def fetch_sitemap_jobs(
    *,
    host: str,
    company_name: str,
    client: httpx.Client | None = None,
    should_fetch_detail: Callable[[str], bool] | None = None,
    store: ReadingStore | None = None,
    now: Callable[[], datetime] | None = None,
    max_reads: int = MAX_READS_PER_POLL,
    pause_seconds: float = PAUSE_SECONDS,
    source: str = SOURCE,
) -> JobList:
    """Read one careers site's sitemap and the postings worth reading.

    ``source`` names the reader the postings are kept under: iCIMS sites
    are read this way under their own name (DIS-09).
    """

    site = site_for(
        host
    )

    store = store or ReadingStore()

    clock = now or (
        lambda: datetime.now(timezone.utc)
    )

    owns_client = client is None

    http = client or httpx.Client(
        timeout=TIMEOUT_SECONDS,
        follow_redirects=True,
        headers={
            "User-Agent": USER_AGENT,
        },
    )

    try:
        listed, site = _read_listing(
            http,
            site,
            host,
        )

        if not listed:
            # An empty or unreadable sitemap is never taken as every
            # posting closing at once.
            raise ValueError(
                f"{host}'s sitemap listed no postings."
            )

        moment = clock()

        keys = {
            entry.external_id: entry.url + READING_SUFFIX
            for entry in listed
        }

        stored = store.load(
            list(keys.values())
        )

        wanted = [
            entry
            for entry in listed
            if not site.titled
            or not entry.title
            or should_fetch_detail is None
            or should_fetch_detail(entry.title)
        ]

        wanted_ids = {
            entry.external_id
            for entry in wanted
        }

        due = [
            entry
            for entry in wanted
            if keys[entry.external_id] not in stored
            or _due(
                *stored[keys[entry.external_id]],
                moment,
                site,
            )
        ][:max_reads]

        fresh: dict[str, Reading] = {}

        for index, entry in enumerate(due):
            if index:
                time.sleep(
                    pause_seconds
                )

            try:
                page = request_with_retry(
                    lambda: http.get(
                        entry.url + site.page_query
                    )
                )

                page.raise_for_status()

                posting = parse_posting_page(
                    page.text
                )

                if posting is not None:
                    posting = with_page_text(
                        posting,
                        page.text,
                        site,
                    )
            except (httpx.HTTPError, ValueError) as error:
                LOGGER.warning(
                    "sitemap_posting_failed host=%s id=%s error=%s",
                    host,
                    entry.external_id,
                    error,
                )

                posting = None

            fresh[keys[entry.external_id]] = (
                Reading(
                    READ,
                    json.dumps(
                        posting,
                        separators=(",", ":"),
                    ),
                )
                if posting is not None
                else Reading(
                    UNREACHABLE,
                )
            )

        store.save(
            fresh,
            moment=moment,
        )

    finally:
        if owns_client:
            http.close()

    readings = {
        key: reading
        for key, (reading, _checked) in stored.items()
    }

    for key, reading in fresh.items():
        # An earlier good reading survives a failed one, as it does in
        # the store.
        if reading.status == READ or key not in readings:
            readings[key] = reading

    jobs: list[CanonicalJob] = []

    for entry in listed:
        reading = readings.get(
            keys[entry.external_id]
        )

        posting = None

        if reading is not None and reading.status == READ and reading.description:
            try:
                posting = json.loads(
                    reading.description
                )
            except ValueError:
                posting = None

        if posting is not None:
            job = canonical_job(
                posting,
                entry,
                company_name=company_name,
            )
        elif site.titled and entry.external_id not in wanted_ids:
            # Rejected on the title in its address: kept, so the board
            # is whole, without a page anyone needed to read.
            job = CanonicalJob(
                source=SOURCE,
                company=company_name,
                external_id=entry.external_id,
                requisition_id=entry.external_id,
                title=entry.title,
                location=entry.city or "Unknown",
                description="",
                official_url=entry.url,
            )
        else:
            # Worth reading and not read yet: left out until it is.
            job = None

        if job is not None:
            jobs.append(
                job
            )

    LOGGER.info(
        "sitemap_read host=%s listed=%d read_now=%d jobs=%d",
        host,
        len(listed),
        len(fresh),
        len(jobs),
    )

    if source != SOURCE:
        jobs = [
            job.model_copy(update={"source": source})
            for job in jobs
        ]

    return JobList(
        jobs,
        complete=True,
    )
