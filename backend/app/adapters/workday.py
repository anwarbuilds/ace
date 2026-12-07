"""Workday CXS adapter for ACE.

Workday hosts each employer on its own tenant:

    https://{tenant}.{wd}.myworkdayjobs.com/{site}

The public JSON API behind that page is:

    POST /wday/cxs/{tenant}/{site}/jobs      list, 20 per page
    GET  /wday/cxs/{tenant}/{site}{path}     one posting, with description

Two properties of that API shape the adapter.

Listing is expensive, detail is not
-----------------------------------

Workday caps a page at twenty postings regardless of the requested
limit, so a two-thousand-posting tenant costs one hundred list requests
(about 85 seconds) before any description is read.

Server-side ``searchText`` cannot be used to narrow this. It behaves as
a fuzzy OR: searching "software engineer" against a 2000-posting tenant
still returns 1719 results, so filtering there would be both ineffective
and lossy.

Detail requests are therefore filtered instead, through an injected
predicate. On a real tenant only 72 of 2000 titles survive ACE's gate,
turning ~300 seconds of detail fetching into ~11.

Shallow postings
----------------

Every listed posting is emitted, including those whose detail was
skipped, because the snapshot is authoritative for lifecycle: omitting
them would mark 1900 live jobs closed on every poll.

Skipped postings carry an empty description. That is safe because the
predicate only skips what the gate already rejects on title alone, and
it is self-healing: if the rules later change so the title qualifies,
the next poll fetches the detail, the content hash changes, and the job
is re-evaluated in full.

The career site's own sitemap (2026-11-18)
------------------------------------------

From 2026-11-16 Workday refused nearly every automated request to the job
API above, other job readers' as well as ACE's. Its robots.txt still
names a sitemap for every career site and allows crawlers on the site's
pages, and both kept answering ACE:

    GET /{site}/siteMap.xml          the newest hundred postings, by link
    GET /{site}/job/{place}/{title}_{req}   one posting's page, whose
                                     schema.org JobPosting gives its
                                     title, description, place and date

A posting's link is ``https://{host}/{site}`` and the path ACE already
stores it under, so the two ways of reading give the same postings. Quick
reads go by the sitemap: one request finds what is new, and only a new
posting whose title could pass costs a page. A full read asks the job
API, which alone lists a board whole and so can close what left; when the
API refuses, it rests (``ApiRest``) and full reads go by the sitemap too,
closing nothing, until the API answers again. A sitemap holds at most a
hundred postings, so a sitemap read never closes anything.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import (
    date,
    datetime,
    timedelta,
    timezone,
)
import html
import re
from typing import TYPE_CHECKING, Any, NamedTuple
import logging
import ssl
import threading
import time
from urllib.parse import unquote
import zlib

import httpx

from backend.app.adapters.html_text import (
    unescape_fully,
)
from backend.app.adapters.retry import (
    RETRYABLE_STATUS_CODES,
    request_with_retry,
)
from backend.app.adapters.sitemap_jobs import (
    _places as posting_places,
    _posted as posting_date,
    _text as posting_text,
    parse_posting_page,
)
from backend.app.adapters.web_bot_auth import (
    Signer,
    configured_signer,
    sign_requests,
)
from backend.app.models.job import (
    CanonicalJob,
    JobList,
)


WORKDAY_SOURCE = "workday"

# Workday silently caps a page at twenty regardless of the requested
# limit, so asking for more only wastes the round trip.
WORKDAY_PAGE_SIZE = 20

REQUEST_TIMEOUT_SECONDS = 25.0

REFUSAL_STATUSES = frozenset({401, 403, 405, 429})

# Workday's search returns at most this many results, and reports this
# as its total, however many postings the tenant has.
WORKDAY_RESULT_CAP = 2000

# List pages per poll, all searches together. Bounds one pathological
# tenant; NVIDIA read whole in slices is about 150.
DEFAULT_MAX_PAGES = 400

DEFAULT_MAX_DETAIL_FETCHES = 400

# Offset pagination means every page after the first can be requested
# independently once the total is known. Some tenants answer a list page
# in five seconds, so fetching them one at a time made a 600-posting
# employer cost nearly three minutes.
#
# Kept deliberately small: this is a courtesy limit on someone else's
# careers site, not a throughput target.
DEFAULT_CONCURRENCY = 2

# Workday's 429 is a refusal of ACE's address, not a hiccup: from
# 2026-11-14 it answered most requests that way. Asking again at once
# only adds to the count, so a refused page fails the read at once and
# the scheduler pauses Workday (runtime.LANE_PAUSES).
LISTING_RETRY_STATUSES = RETRYABLE_STATUS_CODES - {
    429,
}

# A posting's detail ACE already stored is reused instead of fetched
# again on every read; each posting's detail is fetched afresh in one
# hour of every DETAIL_REFRESH_HOURS, chosen by its identifier, so an
# edit still reaches ACE within a day. Before this, every read fetched
# every promising posting's detail: about 17,000 requests an hour.
DETAIL_REFRESH_HOURS = 24


LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:  # the scheduling package imports this module
    from backend.app.scheduling.holds import PlatformHold

# Pages a quick read takes: the newest postings, where a new job appears.
# A board of three pages or fewer is read whole either way.
QUICK_READ_PAGES = 3


class WorkdayPace:
    """One steady speed limit for every Workday request ACE sends (2026-11-17).

    Workday refused most of ACE's requests from 2026-11-16, yet answered
    15 of 18 in a quarter hour when ACE asked gently: it accepts a small
    steady flow and refuses bursts. Every list and detail request waits its
    turn here. The pace rises a quarter after ``RAISE_AFTER`` answers in a
    row, up to ``high``, and halves on a refusal, down to ``low``.
    """

    RAISE_AFTER = 20

    def __init__(
        self,
        *,
        start: float = 6.0,
        low: float = 1.0,
        high: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.per_minute = start
        self.low = low
        self.high = high
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_at = 0.0
        self._answers = 0

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_at)
            self._next_at = slot + 60.0 / self.per_minute
        if slot > now:
            self._sleep(slot - now)

    def answered(self) -> None:
        with self._lock:
            self._answers += 1
            if self._answers < self.RAISE_AFTER or self.per_minute >= self.high:
                return
            self._answers = 0
            self.per_minute = min(self.high, self.per_minute * 1.25)
            rate = self.per_minute
        LOGGER.info("workday_pace per_minute=%.1f change=up", rate)

    def refused(self) -> None:
        with self._lock:
            self._answers = 0
            if self.per_minute <= self.low:
                return
            self.per_minute = max(self.low, self.per_minute / 2)
            rate = self.per_minute
        LOGGER.info("workday_pace per_minute=%.1f change=down", rate)

    def note(self, status: int) -> None:
        if status == 200:
            self.answered()
        elif status in REFUSAL_STATUSES:
            self.refused()

    def set_top(self, high: float) -> None:
        """The highest pace to climb to (the scheduler's setting); never below the floor."""

        with self._lock:
            self.high = max(self.low, float(high))
            self.per_minute = min(self.per_minute, self.high)


# The scheduler's one pace for every Workday request (dispatcher wires it).
PACE = WorkdayPace()

# The career site's sitemap and posting pages answer on their own terms
# (2026-11-18: they answered while the job API refused nearly everything),
# so they keep their own pace, and a refusal from one never slows the other.
PAGE_PACE = WorkdayPace()


class ApiRest:
    """Whether Workday's job API is resting after a refusal (2026-11-18).

    A refused job API is not asked again until the rest ends; reads go by
    the career site's sitemap meanwhile. The first full read after a rest
    asks the API once: a refusal doubles the rest, up to ``cap``; an answer
    ends it.
    """

    def __init__(
        self,
        *,
        first: float = 30 * 60,
        cap: float = 6 * 60 * 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.first = first
        self.cap = cap
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0.0
        self._rest = 0.0

    def resting(self) -> bool:
        with self._lock:
            return self._clock() < self._until

    def refused(self) -> float:
        with self._lock:
            now = self._clock()
            # Boards read at once can be refused together: the rest they
            # started is not lengthened by the others.
            if now < self._until:
                return self._until - now
            self._rest = (
                self.first
                if self._rest <= 0
                else min(self.cap, self._rest * 2)
            )
            self._until = now + self._rest
            rest = self._rest
        LOGGER.warning("workday_api_rest seconds=%d", rest)
        return rest

    def answered(self) -> None:
        with self._lock:
            rested = self._rest > 0
            self._rest = 0.0
            self._until = 0.0
        if rested:
            LOGGER.info("workday_api_answers_again")


# The scheduler's one record of whether the job API is resting.
API_REST = ApiRest()


class _Unpaced:
    def wait(self) -> None:
        return None

    def note(self, status: int) -> None:
        return None


_UNPACED = _Unpaced()


class StoredDetail(NamedTuple):
    """What ACE holds for a posting, from the last time it was read.

    ``title`` lets a sitemap read, which names a posting only by its link,
    hand a posting ACE already holds back unchanged.
    """

    description: str
    location: str
    posted_at: datetime | None
    requisition_id: str | None
    official_url: str
    title: str = ""


def detail_refresh_due(
    external_path: str,
    reference: datetime,
) -> bool:
    """Whether this hour is this posting's hour to fetch its detail afresh."""

    hour = int(reference.timestamp() // 3600)
    slot = zlib.crc32(external_path.encode("utf-8")) % DETAIL_REFRESH_HOURS
    return hour % DETAIL_REFRESH_HOURS == slot

USER_AGENT = (
    "ACE/0.1 "
    "(personal career-intelligence project)"
)


# Workday's bot check (2026-11-16 onward). Cloudflare, in front of every
# Workday career site, began answering automated readers with a bot check:
# HTTP 429 with "cf-mitigated: challenge" and a "Security Check: Enable
# JavaScript and cookies" page, for sitemaps, pages and the job API alike.
# Other readers traced it chiefly to Python's short default cipher list,
# which gives httpx a rare TLS fingerprint (from ACE's own server a plain
# request with OpenSSL's standard list was answered while ACE's was not).
# With the owner's approval (2026-11-19) ACE's Workday reader offers the
# standard OpenSSL list, what curl and most tools offer, and keeps its
# honest name above: no browser disguise, proxy or other address. A bot
# check is still an answer: at the first one, every Workday read in the
# process stops for a day and nothing is retried; each further bot check in a
# row doubles the stop, up to a week (scheduling/holds.py, owner 2026-12-04).
BOT_CHECK_HOLD_SECONDS = 24 * 60 * 60

_STANDARD_TLS: ssl.SSLContext | None = None


def standard_tls() -> ssl.SSLContext:
    """httpx's own context, certificate checks unchanged, offering OpenSSL's
    standard cipher list instead of Python's short one."""

    global _STANDARD_TLS

    if _STANDARD_TLS is None:
        context = httpx.create_ssl_context()
        context.set_ciphers(
            "DEFAULT"
        )
        _STANDARD_TLS = context

    return _STANDARD_TLS


def is_bot_check(
    response: httpx.Response,
) -> bool:
    """Whether Workday's edge answered with a bot check, whatever the status."""

    return (
        response.headers.get(
            "cf-mitigated",
            "",
        ).strip().lower()
        == "challenge"
    )


def stop_at_bot_check(
    hold: PlatformHold | None,
) -> Callable[[httpx.Response], None]:
    """A response hook: at a bot check, hold all of Workday for a day and end
    this read at once (never retried)."""

    def check(
        response: httpx.Response,
    ) -> None:
        if not is_bot_check(
            response
        ):
            # A plain answer: the next bot check stops Workday for a day
            # again (owner, 2026-12-04).
            if (
                hold is not None
                and response.status_code < 400
            ):
                answered = getattr(
                    hold,
                    "answered",
                    None,
                )

                if answered is not None:
                    answered()

            return

        seconds = BOT_CHECK_HOLD_SECONDS

        if hold is not None:
            # Written down where a restart finds it (owner, 2026-12-02); each
            # bot check in a row doubles the stop, up to a week (2026-12-04).
            stop = getattr(
                hold,
                "stop_after_bot_check",
                None,
            )

            if stop is not None:
                seconds = stop()

            else:
                getattr(
                    hold,
                    "hold_lasting",
                    hold.hold,
                )(
                    BOT_CHECK_HOLD_SECONDS
                )

        LOGGER.info(
            "workday_bot_check host=%s status=%d held_hours=%d checks_in_row=%d",
            response.request.url.host,
            response.status_code,
            seconds // 3600,
            (
                hold.checks_in_row()
                if hold is not None
                and hasattr(
                    hold,
                    "checks_in_row",
                )
                else 1
            ),
        )

        from backend.app.scheduling.holds import PlatformHeld

        raise PlatformHeld(
            "workday is paused after refusals; this read waits for the pause to end"
        )

    return check


def held_before_sending(
    hold: PlatformHold | None,
) -> Callable[[httpx.Request], None]:
    """A request hook: a request that waited its turn (the pace) while a stop
    began is not sent (2026-12-04: such requests reached Workday about ten
    seconds after its bot checks)."""

    def check(
        request: httpx.Request,
    ) -> None:
        if hold is not None:
            hold.check(
                "workday"
            )

    return check


_CONFIGURED_SIGNER = object()


def workday_client(
    *,
    hold: PlatformHold | None = None,
    accept: str = "application/json",
    transport: httpx.BaseTransport | None = None,
    signer: Signer | None | object = _CONFIGURED_SIGNER,
) -> httpx.Client:
    """The client every Workday read uses: ACE's honest name, the standard
    cipher list, a stop at the first bot check, and, once a key is
    configured, ACE's Web Bot Auth signature on every request (owner,
    2026-12-07): the honest way to be told apart from other readers."""

    if signer is _CONFIGURED_SIGNER:
        signer = configured_signer()

    return httpx.Client(
        timeout=REQUEST_TIMEOUT_SECONDS,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
        },
        verify=standard_tls(),
        event_hooks={
            "request": [
                held_before_sending(
                    hold
                ),
                sign_requests(
                    signer  # type: ignore[arg-type]
                ),
            ],
            "response": [
                stop_at_bot_check(
                    hold
                )
            ],
        },
        transport=transport,
    )


def _postings(
    body: dict[str, Any],
) -> list[dict[str, Any]]:
    postings = body.get(
        "jobPostings"
    )

    if not isinstance(
        postings,
        list,
    ):
        return []

    return [
        posting
        for posting in postings
        if isinstance(
            posting,
            dict,
        )
    ]


def _total(
    body: dict[str, Any],
) -> int:
    total = body.get(
        "total"
    )

    return (
        total
        if isinstance(
            total,
            int,
        )
        else 0
    )


# Facets tried first when splitting a capped tenant. Job family is a
# true partition -- every posting has exactly one -- and usually the
# finest one that is.
PREFERRED_PARTITIONS = (
    "jobFamilyGroup",
    "Location_Country",
    "workerSubType",
    "timeType",
)


def _partition(
    body: dict[str, Any],
) -> tuple[str, list[str]] | None:
    """A facet whose every value fits under the cap, and its values.

    It must account for at least as many postings as the capped total,
    or some postings carry no value of it and would be missed. Nested
    facets (location hierarchies) are not used: their values overlap.
    """

    candidates: dict[str, tuple[int, int, list[str]]] = {}

    for facet in body.get(
        "facets"
    ) or []:
        if not isinstance(
            facet,
            dict,
        ):
            continue

        parameter = facet.get(
            "facetParameter"
        )

        values = facet.get(
            "values"
        ) or []

        if not parameter or not values or any(
            "facetParameter" in value
            for value in values
            if isinstance(
                value,
                dict,
            )
        ):
            continue

        counts = [
            value.get("count") or 0
            for value in values
            if isinstance(
                value,
                dict,
            )
        ]

        ids = [
            str(value.get("id"))
            for value in values
            if isinstance(
                value,
                dict,
            )
            and value.get("id")
        ]

        if len(ids) != len(counts):
            continue

        candidates[parameter] = (
            sum(counts),
            max(counts),
            ids,
        )

    ordered = [
        name
        for name in PREFERRED_PARTITIONS
        if name in candidates
    ] + sorted(
        name
        for name in candidates
        if name not in PREFERRED_PARTITIONS
    )

    for name in ordered:
        covered, largest, ids = candidates[name]

        if (
            largest < WORKDAY_RESULT_CAP
            and covered >= WORKDAY_RESULT_CAP
        ):
            return name, ids

    return None


class WorkdaySourceError(RuntimeError):
    """Raised when a Workday source is misconfigured."""


def parse_source_account(
    source_account: str,
) -> tuple[str, str]:
    """Split a Workday source account into tenant and site.

    Workday identity needs both parts, so ACE stores them as
    ``tenant/site``:

        nvidia/NVIDIAExternalCareerSite
    """

    normalized = source_account.strip().strip(
        "/"
    )

    parts = [
        part
        for part in normalized.split(
            "/"
        )
        if part
    ]

    if len(parts) != 2:
        raise WorkdaySourceError(
            (
                "Workday source_account must be "
                "'tenant/site', received "
                f"{source_account!r}."
            )
        )

    return (
        parts[0],
        parts[1],
    )


def api_tenant(
    tenant: str,
) -> str:
    """The tenant as Workday's job API names it.

    A host name cannot hold an underscore, so a tenant such as
    ``vhr_genband`` is served at ``vhr-genband.wd1.myworkdayjobs.com``,
    while its job list answers only at ``/wday/cxs/vhr_genband/...``:
    the hyphenated form gets HTTP 422. Six boards registered from feed
    links (Amerisure, Sallie Mae, Castleton, Magnite, Ribbon, EPRI) were
    switched off as unreadable for exactly this, measured 2026-11-10.
    The board's identity keeps the form it was registered under.
    """

    return tenant.replace(
        "-",
        "_",
    )


def _require_host(
    source_host: str | None,
) -> str:
    """Require the tenant host.

    The Workday data-centre number differs per tenant (wd1, wd5, wd101)
    and cannot be derived, so it must be configured.
    """

    normalized = (
        source_host or ""
    ).strip().lower()

    if not normalized:
        raise WorkdaySourceError(
            (
                "Workday sources require "
                "source_host, for example "
                "'nvidia.wd5.myworkdayjobs.com'."
            )
        )

    return normalized.rstrip(
        "/"
    )


def _clean_html(
    value: str | None,
) -> str:
    """Convert Workday description HTML into normalized plain text."""

    if not value:
        return ""

    decoded = unescape_fully(
        value
    )

    without_tags = re.sub(
        r"<[^>]+>",
        " ",
        decoded,
    )

    return re.sub(
        r"\s+",
        " ",
        without_tags,
    ).strip()


RELATIVE_POSTED_PATTERN = re.compile(
    r"posted\s+(?P<count>\d+)\+?\s*"
    r"(?P<unit>day|days|month|months|hour|hours)\s*ago",
    re.IGNORECASE,
)


def _day(
    value: datetime,
) -> datetime:
    """The UTC calendar day ``value`` falls on, as midnight UTC."""

    if value.tzinfo is None:
        value = value.replace(
            tzinfo=timezone.utc
        )

    value = value.astimezone(
        timezone.utc
    )

    return datetime(
        value.year,
        value.month,
        value.day,
        tzinfo=timezone.utc,
    )


def _read_posted_label(
    value: object,
    *,
    reference: datetime,
) -> tuple[datetime, bool] | None:
    """The day a relative label names, and whether it is open ended.

    "Posted 30+ Days Ago" is open ended: it names no day, only that the
    posting is at least that old.
    """

    if not isinstance(
        value,
        str,
    ):
        return None

    text = value.strip().lower()

    if not text:
        return None

    if "today" in text:
        return _day(reference), False

    if "yesterday" in text:
        return (
            _day(reference)
            - timedelta(
                days=1
            ),
            False,
        )

    match = RELATIVE_POSTED_PATTERN.search(
        text
    )

    if match is None:
        return None

    count = int(
        match.group(
            "count"
        )
    )

    open_ended = "+" in match.group(0)

    unit = match.group(
        "unit"
    ).lower()

    if unit.startswith(
        "hour"
    ):
        return (
            _day(
                reference
                - timedelta(
                    hours=count
                )
            ),
            open_ended,
        )

    if unit.startswith(
        "month"
    ):
        return (
            _day(reference)
            - timedelta(
                days=count * 30
            ),
            open_ended,
        )

    return (
        _day(reference)
        - timedelta(
            days=count
        ),
        open_ended,
    )


def parse_posted_on(
    value: object,
    *,
    reference: datetime,
) -> datetime | None:
    """Parse Workday's relative posting label into the day it names.

    Workday reports list-level recency as prose: "Posted Today",
    "Posted Yesterday", "Posted 3 Days Ago", "Posted 30+ Days Ago".

    The label names a day, so the answer is that day, at midnight UTC,
    the same form as the detail endpoint's ``startDate``. It used to be
    the moment of reading minus so many days, which moved with every
    read: on 2026-11-09 97% of Workday postings counted as edited on
    every poll, about 725,000 needless re-evaluations and rewrites an
    hour, and their "posted" times claimed a time of day Workday never
    gave.

    The detail endpoint carries a real ``startDate``, which is preferred
    wherever available. This exists for postings whose detail was
    skipped.
    """

    read = _read_posted_label(
        value,
        reference=reference,
    )

    return (
        None
        if read is None
        else read[0]
    )


def steady_posted_on(
    value: object,
    *,
    reference: datetime,
    stored: datetime | None,
) -> datetime | None:
    """The day a label names, keeping the stored day while they agree.

    Workday counts days on its own clock, not on UTC, so near midnight
    the same posting can name two neighbouring days on two reads. A
    stored day within one day of what the label names now still
    stands, and so does any old enough day under an open-ended label
    such as "30+ Days Ago", which names no day at all. A label that
    disagrees by more, as on a posting taken down and put up again, is
    a real change and replaces it.

    A stored value with a time of day is the old moving estimate. It is
    replaced once by the day, and holds from then on.
    """

    read = _read_posted_label(
        value,
        reference=reference,
    )

    if read is None:
        return None

    estimate, open_ended = read

    if stored is None:
        return estimate

    if stored.tzinfo is None:
        stored = stored.replace(
            tzinfo=timezone.utc
        )

    stored = stored.astimezone(
        timezone.utc
    )

    if stored != _day(stored):
        return estimate

    slack = timedelta(
        days=1
    )

    if open_ended:
        return (
            stored
            if stored <= estimate + slack
            else estimate
        )

    return (
        stored
        if abs(stored - estimate) <= slack
        else estimate
    )


def parse_start_date(
    value: object,
) -> datetime | None:
    """Parse the detail endpoint's ISO ``startDate``."""

    if not isinstance(
        value,
        str,
    ):
        return None

    normalized = value.strip()

    if not normalized:
        return None

    try:
        parsed = date.fromisoformat(
            normalized[:10]
        )

    except ValueError:
        return None

    return datetime(
        parsed.year,
        parsed.month,
        parsed.day,
        tzinfo=timezone.utc,
    )


def _external_id(
    posting: dict[str, Any],
) -> str | None:
    """Return the durable identity of one listed posting.

    ``externalPath`` embeds the requisition id and is stable for the
    life of the posting, which makes it the natural identity.
    """

    path = posting.get(
        "externalPath"
    )

    if not isinstance(
        path,
        str,
    ):
        return None

    normalized = path.strip()

    return normalized or None


def _requisition_id(
    posting: dict[str, Any],
) -> str | None:
    """Extract a requisition id from a listing's bullet fields."""

    bullets = posting.get(
        "bulletFields"
    )

    if not isinstance(
        bullets,
        list,
    ):
        return None

    for bullet in bullets:
        if not isinstance(
            bullet,
            str,
        ):
            continue

        candidate = bullet.strip()

        # Requisition ids look like JR0286800; the other bullet is
        # usually a marketing label such as "Spotlight Job".
        if re.fullmatch(
            r"[A-Z]{1,4}[-_]?\d{3,}",
            candidate,
        ):
            return candidate

    return None


_LOCATION_COUNT = re.compile(
    r"^\s*(\d+)\s+locations?\s*$",
    re.IGNORECASE,
)


def _listed_location(
    locations_text: str,
    external_path: str,
) -> str:
    """The listing's location, or the one the posting's own path names.

    Some tenants list no location at all -- Accenture, Parsons, Levi's --
    and every tenant lists a posting open in several places as "2
    Locations". Unless its detail was read, that was all ACE stored, and
    the gate cannot place "2 Locations" in the US: on 2026-10-07, 44,000
    postings were stored that way and 166 were rejected for nothing but
    their location, Accenture's Seattle "AI Native Software Engineer"
    among them. The posting's path always names its primary location,
    "/job/Seattle-1191-2nd-Avenue-Corp/...", and the detail, when it is
    read, still replaces this with every location in full.
    """

    count = _LOCATION_COUNT.match(
        locations_text
    )

    if locations_text and not count:
        return locations_text

    segments = external_path.split(
        "/"
    )

    primary = ""

    if (
        len(segments) >= 4
        and segments[1] == "job"
    ):
        primary = " ".join(
            unquote(
                segments[2]
            )
            .replace(
                "-",
                " ",
            )
            .split()
        )

    if not primary:
        return locations_text

    if count and int(count.group(1)) > 1:
        return (
            f"{primary} + "
            f"{int(count.group(1)) - 1} more"
        )

    return primary


def _detail_location(
    info: dict[str, Any],
) -> str:
    """Join the primary and additional locations of one posting."""

    parts: list[str] = []

    primary = info.get(
        "location"
    )

    if isinstance(
        primary,
        str,
    ) and primary.strip():
        parts.append(
            primary.strip()
        )

    additional = info.get(
        "additionalLocations"
    )

    if isinstance(
        additional,
        list,
    ):
        for item in additional:
            if isinstance(
                item,
                str,
            ) and item.strip():
                parts.append(
                    item.strip()
                )

    return "; ".join(
        parts
    )


def _public_url(
    *,
    host: str,
    site: str,
    external_path: str,
) -> str:
    """Build the employer-facing posting URL."""

    return (
        f"https://{host}/{site}"
        f"{external_path}"
    )


# A career site's sitemap lists at most this many postings, the newest:
# 100 on a 133-posting board, measured 2026-11-18, and all six on a
# six-posting one.
SITEMAP_LIMIT = 100

# A page's description shorter than this is a stub, not one the gate can
# read requirements from; the stored one, if any, stands instead.
MIN_PAGE_DESCRIPTION_CHARS = 200

_SITEMAP_LOC = re.compile(
    r"<loc>\s*([^<\s]+)\s*</loc>",
    re.IGNORECASE,
)


def sitemap_url(
    *,
    host: str,
    site: str,
) -> str:
    """The sitemap robots.txt names for one career site."""

    return f"https://{host}/{site}/siteMap.xml"


def sitemap_paths(
    markup: str,
    *,
    host: str,
    site: str,
) -> list[str]:
    """Each posting's path in a career site's sitemap, in its order.

    ``<loc>https://{host}/{site}/job/{place}/{title}_{req}</loc>`` gives
    ``/job/{place}/{title}_{req}``: the path ACE stores a Workday posting
    under (the job API's ``externalPath``). Alternate-language links, other
    hosts and other sites are left out.
    """

    prefix = f"https://{host}/{site}/".lower()

    paths: list[str] = []

    seen: set[str] = set()

    for found in _SITEMAP_LOC.findall(
        markup
    ):
        link = html.unescape(
            found
        )

        if not link.lower().startswith(
            prefix
        ):
            continue

        path = "/" + link[len(prefix):]

        if (
            not path.startswith("/job/")
            or path in seen
        ):
            continue

        seen.add(
            path
        )

        paths.append(
            path
        )

    return paths


def slug_title(
    external_path: str,
) -> str:
    """A posting's title as its link spells it.

    Workday writes each character of a title that is not a letter or a
    digit as a hyphen: "Software-Engineer--Backend-_R123" is "Software
    Engineer (Backend)". Punctuation is lost, words are not; the posting's
    page, when it is read, gives the title in full.
    """

    last = external_path.rstrip(
        "/"
    ).rsplit(
        "/",
        1,
    )[-1]

    words = (
        last.rsplit(
            "_",
            1,
        )[0]
        if "_" in last
        else last
    )

    return " ".join(
        unquote(
            words
        )
        .replace(
            "-",
            " ",
        )
        .split()
    )


class PagePosting(NamedTuple):
    """What a posting's own page says of it."""

    title: str
    description: str
    location: str
    posted_at: datetime | None
    requisition_id: str | None


def read_posting_page(
    markup: str,
) -> PagePosting | None:
    """The posting a Workday page describes itself with, or None.

    The page carries a schema.org ``JobPosting`` for search engines; a page
    without one is not a live posting.
    """

    posting = parse_posting_page(
        markup
    )

    if posting is None:
        return None

    identifier = posting.get(
        "identifier"
    )

    requisition = (
        identifier.get("value")
        if isinstance(
            identifier,
            dict,
        )
        else None
    )

    return PagePosting(
        title=" ".join(
            unescape_fully(
                str(
                    posting.get("title")
                    or ""
                )
            ).split()
        ),
        description=posting_text(
            posting.get(
                "description"
            )
        ),
        location="; ".join(
            posting_places(
                posting
            )
        ),
        posted_at=posting_date(
            posting.get(
                "datePosted"
            )
        ),
        requisition_id=(
            str(requisition).strip()
            or None
            if requisition
            else None
        ),
    )


def read_by_sitemap(
    *,
    http: httpx.Client,
    host: str,
    site: str,
    company_name: str,
    should_fetch_detail: (
        Callable[[str], bool] | None
    ),
    known_posted: Mapping[str, datetime] | None,
    known_details: Mapping[str, StoredDetail] | None,
    reference: datetime,
    max_detail_fetches: int,
    concurrency: int,
    pace: "WorkdayPace | _Unpaced",
) -> JobList:
    """One career site's newest postings, read by its sitemap.

    A posting ACE already holds is handed back as ACE holds it, so nothing
    is rewritten. A new posting whose title could pass, or a held one in its
    daily refresh hour, has its page read. A refused page stops page reads
    for this read; the sitemap's own refusal is the read's. Never complete:
    a sitemap holds only the newest postings.
    """

    pace.wait()

    response = http.get(
        sitemap_url(
            host=host,
            site=site,
        ),
        headers={
            "Accept": "application/xml, text/xml",
        },
    )

    pace.note(
        response.status_code
    )

    response.raise_for_status()

    paths = sitemap_paths(
        response.text,
        host=host,
        site=site,
    )[:SITEMAP_LIMIT]

    stored = known_details or {}

    def title_of(
        path: str,
    ) -> str:
        kept = stored.get(
            path
        )

        return (
            kept.title
            if kept is not None and kept.title
            else slug_title(
                path
            )
        )

    wanted = [
        path
        for path in paths
        if title_of(path)
        and (
            should_fetch_detail is None
            or should_fetch_detail(
                title_of(path)
            )
        )
    ]

    wanted = [
        path
        for path in wanted
        if not (
            path in stored
            and stored[path].description
            and not detail_refresh_due(
                path,
                reference,
            )
        )
    ][
        :max_detail_fetches
    ]

    refused: list[int] = []

    def read_page(
        path: str,
    ) -> PagePosting | None:
        if refused:
            return None

        pace.wait()

        answer = http.get(
            _public_url(
                host=host,
                site=site,
                external_path=path,
            ),
            headers={
                "Accept": "text/html,application/xhtml+xml",
            },
        )

        pace.note(
            answer.status_code
        )

        if answer.status_code in REFUSAL_STATUSES:
            refused.append(
                answer.status_code
            )

            return None

        if answer.status_code != 200:
            return None

        return read_posting_page(
            answer.text
        )

    pages: dict[str, PagePosting] = {}

    if wanted:
        with ThreadPoolExecutor(
            max_workers=concurrency
        ) as pool:
            for path, page in zip(
                wanted,
                pool.map(
                    read_page,
                    wanted,
                ),
            ):
                if page is not None:
                    pages[path] = page

    jobs: list[CanonicalJob] = []

    for path in paths:
        kept = stored.get(
            path
        )

        page = pages.get(
            path
        )

        title = (
            (page.title if page is not None else "")
            or (kept.title if kept is not None else "")
            or slug_title(path)
        )

        if not title:
            continue

        description = (
            kept.description
            if kept is not None
            else ""
        )

        if (
            page is not None
            and len(page.description)
            >= MIN_PAGE_DESCRIPTION_CHARS
        ):
            description = page.description

        location = (
            (page.location if page is not None else "")
            or (kept.location if kept is not None else "")
            or _listed_location(
                "",
                path,
            )
        )

        posted_at = (
            (page.posted_at if page is not None else None)
            or (kept.posted_at if kept is not None else None)
            or (
                known_posted.get(path)
                if known_posted
                else None
            )
        )

        requisition_id = (
            (page.requisition_id if page is not None else None)
            or (kept.requisition_id if kept is not None else None)
        )

        official_url = (
            kept.official_url
            if kept is not None and kept.official_url
            else _public_url(
                host=host,
                site=site,
                external_path=path,
            )
        )

        jobs.append(
            CanonicalJob(
                source=WORKDAY_SOURCE,
                company=company_name,
                external_id=path,
                requisition_id=requisition_id,
                title=title,
                location=location,
                description=description,
                official_url=official_url,
                posted_at=posted_at,
                updated_at=None,
            )
        )

    LOGGER.info(
        "workday_sitemap_read host=%s site=%s postings=%d pages_read=%d pages_refused=%d",
        host,
        site,
        len(jobs),
        len(pages),
        len(refused),
    )

    return JobList(
        jobs,
        complete=False,
    )


def fetch_workday_jobs(
    *,
    source_account: str,
    company_name: str,
    source_host: str | None,
    should_fetch_detail: (
        Callable[[str], bool] | None
    ) = None,
    client: httpx.Client | None = None,
    now: datetime | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_detail_fetches: int = (
        DEFAULT_MAX_DETAIL_FETCHES
    ),
    concurrency: int = DEFAULT_CONCURRENCY,
    known_posted: Mapping[str, datetime] | None = None,
    known_details: Mapping[str, StoredDetail] | None = None,
    quick: bool = False,
    pace: WorkdayPace | None = None,
    crawl: bool = False,
    page_pace: WorkdayPace | None = None,
    api_rest: ApiRest | None = None,
    bot_check_hold: PlatformHold | None = None,
) -> list[CanonicalJob]:
    """Fetch and normalize one Workday tenant's public postings.

    ``should_fetch_detail`` receives a posting title and decides whether
    the expensive detail request is worth making. Composition wires this
    to ACE's eligibility gate so the adapter itself stays free of
    eligibility knowledge.

    ``known_posted`` is the posted day ACE already holds for each
    posting, by its identifier, so a list label that still agrees with
    it leaves it alone (``steady_posted_on``).

    ``known_details`` is what each posting's detail gave ACE before; it is
    reused instead of fetched again (``DETAIL_REFRESH_HOURS``), and kept
    when a fresh detail read fails, so a refusal never blanks a stored
    description.

    ``quick`` reads only the newest ``QUICK_READ_PAGES`` pages and never
    slices a capped board; the read is then partial unless the board fits,
    so it closes nothing. Every request waits its turn on ``pace``; the
    scheduler passes ``PACE``, and with none a request is not held back.

    ``crawl`` (the scheduler's way) reads by the career site's sitemap
    instead for a quick read, and for a full read while ``api_rest`` says
    the job API is resting; a full read the job API refuses rests it and
    goes by the sitemap. Sitemap and page requests wait on ``page_pace``.
    """

    pace = pace or _UNPACED

    page_pace = page_pace or _UNPACED

    if quick:
        max_pages = min(max_pages, QUICK_READ_PAGES)

    tenant, site = parse_source_account(
        source_account
    )

    tenant = api_tenant(
        tenant
    )

    host = _require_host(
        source_host
    )

    reference = (
        now
        if now is not None
        else datetime.now(
            timezone.utc
        )
    )

    owns_client = client is None

    http = (
        client
        if client is not None
        else workday_client(
            hold=bot_check_hold,
        )
    )

    list_url = (
        f"https://{host}/wday/cxs/"
        f"{tenant}/{site}/jobs"
    )

    jobs: list[CanonicalJob] = []

    seen_paths: set[str] = set()

    def fetch_page(
        offset: int,
        facets: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        """Fetch one page of listings, as the whole response body."""

        def send():
            pace.wait()
            answer = http.post(
                list_url,
                json={
                    "appliedFacets": facets or {},
                    "limit": (
                        WORKDAY_PAGE_SIZE
                    ),
                    "offset": offset,
                    "searchText": "",
                },
            )
            pace.note(answer.status_code)
            return answer

        response = request_with_retry(
            send,
            retry_statuses=LISTING_RETRY_STATUSES,
        )

        response.raise_for_status()

        body = response.json()

        return (
            body
            if isinstance(
                body,
                dict,
            )
            else {}
        )

    def read_search(
        facets: dict[str, list[str]] | None,
        first: dict[str, Any],
        budget: list[int],
    ) -> tuple[list[dict[str, Any]], bool]:
        """Every posting one search returns, and whether that was all.

        ``first`` is the search's first page, already fetched; the rest
        are requested concurrently once its total is known. Pages past
        what is left of ``budget`` are not requested, and the search is
        then reported as read in part.
        """

        total = _total(
            first
        )

        page_count = max(
            1,
            -(-min(total, WORKDAY_RESULT_CAP) // WORKDAY_PAGE_SIZE),
        )

        allowed = max(
            1,
            min(
                page_count,
                budget[0],
            ),
        )

        budget[0] -= allowed

        pages = [
            _postings(
                first
            ),
        ]

        offsets = [
            index * WORKDAY_PAGE_SIZE
            for index in range(
                1,
                allowed,
            )
        ]

        if offsets:
            with ThreadPoolExecutor(
                max_workers=concurrency
            ) as pool:
                pages.extend(
                    pool.map(
                        lambda offset: _postings(
                            fetch_page(
                                offset,
                                facets,
                            )
                        ),
                        offsets,
                    )
                )

        return (
            [
                posting
                for page in pages
                for posting in page
            ],
            allowed == page_count,
        )

    refused_detail: list[int] = []

    def fetch_detail(
        external_path: str,
    ) -> dict[str, Any] | None:
        """Fetch one posting's detail record. None after a refusal."""

        if refused_detail:
            return None

        pace.wait()

        response = http.get(
            (
                f"https://{host}/wday/cxs/"
                f"{tenant}/{site}"
                f"{external_path}"
            )
        )

        pace.note(response.status_code)

        if response.status_code in REFUSAL_STATUSES:
            # Stop asking for details this read; stored ones stand in.
            refused_detail.append(
                response.status_code
            )

            return None

        if response.status_code != 200:
            return None

        info = response.json().get(
            "jobPostingInfo"
        )

        return (
            info
            if isinstance(
                info,
                dict,
            )
            else None
        )

    def by_sitemap() -> JobList:
        return read_by_sitemap(
            http=http,
            host=host,
            site=site,
            company_name=company_name,
            should_fetch_detail=should_fetch_detail,
            known_posted=known_posted,
            known_details=known_details,
            reference=reference,
            max_detail_fetches=max_detail_fetches,
            concurrency=concurrency,
            pace=page_pace,
        )

    # Whether the job API is being read, so that only its refusal, not the
    # sitemap's, rests it and sends the read to the sitemap.
    asking_api = [
        False,
    ]

    try:
        if crawl and (
            quick
            or (
                api_rest is not None
                and api_rest.resting()
            )
        ):
            try:
                return by_sitemap()

            except httpx.HTTPStatusError as exc:
                # No sitemap at this address -- a site registered under
                # other capitals, say: the job API reads it as before,
                # unless it is resting.
                if exc.response.status_code != 404 or (
                    api_rest is not None
                    and api_rest.resting()
                ):
                    raise

                LOGGER.info(
                    "workday_sitemap_missing host=%s site=%s",
                    host,
                    site,
                )

        asking_api[0] = True

        first = fetch_page(
            0
        )

        if api_rest is not None:
            api_rest.answered()

        if not _postings(
            first
        ):
            return []

        budget = [
            max_pages,
        ]

        everything: list[dict[str, Any]] | None = None

        complete = True

        # Workday's search stops at 2,000 results however many the
        # tenant has: NVIDIA reported a total of 2,000 while its own
        # job-family counts came to 2,679. Such a tenant is read in
        # slices that each fit -- one per value of a facet that
        # partitions the board -- and the slices together are the
        # whole board.
        capped = _total(
            first
        ) >= WORKDAY_RESULT_CAP

        partition = (
            _partition(
                first
            )
            if capped and not quick
            else None
        )

        if partition is not None:
            parameter, values = partition

            everything = []

            for value_id in values:
                facets = {
                    parameter: [
                        value_id,
                    ],
                }

                part, whole = read_search(
                    facets,
                    fetch_page(
                        0,
                        facets,
                    ),
                    budget,
                )

                if not whole:
                    everything = None

                    break

                everything.extend(
                    part
                )

        if everything is None:
            # Not capped, or capped with no facet that splits it.
            everything, whole = read_search(
                None,
                first,
                budget,
            )

            # Part of a board is still worth reading, but it is not
            # evidence that anything left it.
            complete = whole and not capped

        listings: list[
            dict[str, Any]
        ] = []

        for posting in everything:
            path = _external_id(
                posting
            )

            if (
                path is None
                or path in seen_paths
            ):
                continue

            seen_paths.add(
                path
            )

            listings.append(
                posting
            )

        # Decide which postings deserve the expensive detail request
        # before making any of them.
        wanted: list[str] = []

        for posting in listings:
            title = str(
                posting.get(
                    "title"
                )
                or ""
            ).strip()

            if not title:
                continue

            if (
                should_fetch_detail is None
                or should_fetch_detail(
                    title
                )
            ):
                path = _external_id(
                    posting
                )

                if path is not None:
                    wanted.append(
                        path
                    )

        stored = known_details or {}

        # Reuse what ACE stored, except in each posting's refresh hour.
        reused = {
            path
            for path in wanted
            if path in stored
            and stored[path].description
            and not detail_refresh_due(
                path,
                reference,
            )
        }

        wanted = [
            path
            for path in wanted
            if path not in reused
        ][
            :max_detail_fetches
        ]

        details: dict[
            str,
            dict[str, Any],
        ] = {}

        if wanted:
            with ThreadPoolExecutor(
                max_workers=concurrency
            ) as pool:
                for path, info in zip(
                    wanted,
                    pool.map(
                        fetch_detail,
                        wanted,
                    ),
                ):
                    if info is not None:
                        details[path] = info

        for posting in listings:
            external_path = _external_id(
                posting
            )

            if external_path is None:
                continue

            title = str(
                posting.get(
                    "title"
                )
                or ""
            ).strip()

            if not title:
                continue

            official_url = _public_url(
                host=host,
                site=site,
                external_path=(
                    external_path
                ),
            )

            description = ""

            location = _listed_location(
                str(
                    posting.get(
                        "locationsText"
                    )
                    or ""
                ).strip(),
                external_path,
            )

            posted_at = steady_posted_on(
                posting.get(
                    "postedOn"
                ),
                reference=reference,
                stored=(
                    known_posted.get(
                        external_path
                    )
                    if known_posted
                    else None
                ),
            )

            requisition_id = (
                _requisition_id(
                    posting
                )
            )

            info = details.get(
                external_path
            )

            kept = stored.get(
                external_path
            )

            if info is None and kept is not None and kept.description:
                description = kept.description
                location = kept.location or location
                posted_at = kept.posted_at or posted_at
                requisition_id = kept.requisition_id or requisition_id
                official_url = kept.official_url or official_url

            if info is not None:
                description = _clean_html(
                    info.get(
                        "jobDescription"
                    )
                )

                detail_location = (
                    _detail_location(
                        info
                    )
                )

                if detail_location:
                    location = (
                        detail_location
                    )

                posted_at = (
                    parse_start_date(
                        info.get(
                            "startDate"
                        )
                    )
                    or posted_at
                )

                requisition_id = (
                    str(
                        info.get(
                            "jobReqId"
                        )
                        or ""
                    ).strip()
                    or requisition_id
                )

                external_official = info.get(
                    "externalUrl"
                )

                if isinstance(
                    external_official,
                    str,
                ) and external_official.startswith(
                    "http"
                ):
                    official_url = (
                        external_official.strip()
                    )

            jobs.append(
                CanonicalJob(
                    source=WORKDAY_SOURCE,
                    company=company_name,
                    external_id=(
                        external_path
                    ),
                    requisition_id=(
                        requisition_id
                    ),
                    title=title,
                    location=location,
                    description=description,
                    official_url=(
                        official_url
                    ),
                    posted_at=posted_at,
                    updated_at=None,
                )
            )

        asking_api[0] = False

    except httpx.HTTPStatusError as exc:
        if not (
            crawl
            and asking_api[0]
            and exc.response.status_code
            in REFUSAL_STATUSES
        ):
            raise

        asking_api[0] = False

        if api_rest is not None:
            api_rest.refused()

        return by_sitemap()

    finally:
        if owns_client:
            http.close()

    return JobList(
        jobs,
        complete=complete,
    )
