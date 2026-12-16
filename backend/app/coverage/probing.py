"""Finding a company's job board when nobody has told you the token.

Greenhouse, Lever and Ashby each publish a clean public API per board
and none of them publishes a list of boards. That single fact is what
caps ACE's coverage at 20%: it can read any board, and only knows 129
of them.

The token is usually the company name with the punctuation removed, so
guessing works often enough to be worth doing. It also fails in the
two ways that matter, and both are handled here rather than trusted.

**A guess can hit the wrong company.** "Applied Materials" reduces to
"applied", which is a live Ashby board belonging to Applied Intuition.
Subscribing to it would fill the queue with another employer's jobs
under a name the user recognises, which is worse than missing them.
Every candidate is therefore verified against the board's own content
before it is offered.

**A company's token can be nothing like its name.** Current's board is
"current81", and "current" is a different employer's live board. No
amount of guessing finds that, so the careers page is read for the
token it embeds.

Nothing here writes to the database. Discovery proposes; a human
confirms.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit

from backend.app.coverage.benchmark import normalise_company
from backend.app.coverage.identity import (
    name_keys, read_board_evidence, resolve_employer, shared_board_reason, staging_host_reason,
)
from backend.app.coverage.companies import is_namesake


# One name for every request ACE makes (backend/app/polite.py); robots.txt groups are matched on "ace".
from backend.app.polite import USER_AGENT  # noqa: E402

TIMEOUT_SECONDS = 8.0


# Enough of the board to tell whose it is without pulling every job.
VERIFY_SAMPLE = 25

# How much of a careers page to read.
#
# This was 200KB, and Zendesk's careers page is bigger than that: the
# Workday link sat past the cut, so the page was fetched, parsed, found
# to contain no board, and written off. The company looked unreachable
# and the reason was a buffer size. Marketing pages carrying inlined
# CSS and JSON-LD run large, so the limit has to clear them rather than
# a hand-written page.
PAGE_READ_BYTES = 800_000


@dataclass(
    frozen=True,
    slots=True,
)
class BoardCandidate:
    """A board that might belong to a company."""

    company: str

    source_type: str

    source_account: str

    job_count: int

    # Why this is believed to be the right company's board. Recorded so
    # a human confirming it can see the reasoning rather than a score.
    evidence: str

    # Where to poll, for the boards whose account does not say. A
    # Greenhouse token implies its own host; a Workday account is a
    # tenant and a site path, and which of Workday's several dozen
    # hosts serves that tenant is a separate fact. Polling cannot
    # start without it, so discovery has to carry it.
    source_host: str = ""

    identity_state: str = ''


@dataclass(
    frozen=True,
    slots=True,
)
class BoardRef:
    """A board some page points at, before anyone has checked whose.

    Deliberately not a BoardCandidate. A candidate has been verified
    and carries the reason; this is only "a link on a page said this",
    which is the input to verification and never a substitute for it.
    """

    source_type: str

    token: str

    source_host: str = ""


def token_guesses(
    company: str,
) -> list[str]:
    """Return board tokens worth trying for a company name.

    Ordered most to least likely, and deliberately short. Every extra
    guess is another request against someone else's API and another
    chance to match an unrelated board.
    """

    key = normalise_company(
        company
    )

    if not key:
        return []

    words = key.split()

    joined = "".join(
        words
    )

    guesses = [
        joined,
        "-".join(
            words
        ),
    ]

    # "Ramp" from "Ramp Financial". Only when the first word is
    # substantial: "the" or "ai" alone matches anything.
    if len(words) > 1 and len(words[0]) >= 4:
        guesses.append(
            words[0]
        )

    seen: set[str] = set()

    return [
        guess
        for guess in guesses
        if len(guess) >= 3
        and not (
            guess in seen
            or seen.add(
                guess
            )
        )
    ]


def _fetch_json(
    url: str,
    *,
    opener=urllib.request.urlopen,
):
    """Return decoded JSON, or None when the board does not answer."""

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
        },
    )

    try:
        with opener(
            request,
            timeout=TIMEOUT_SECONDS,
        ) as response:
            if response.status != 200:
                return None

            return json.loads(
                response.read().decode(
                    "utf-8",
                    "replace",
                )
            )
    except Exception:
        return None


def board_endpoints(
    token: str,
) -> list[tuple[str, str]]:
    """Return (source_type, url) for each ATS worth trying."""

    return [
        (
            "greenhouse",
            "https://boards-api.greenhouse.io"
            f"/v1/boards/{token}/jobs",
        ),
        (
            "ashby",
            "https://api.ashbyhq.com"
            f"/posting-api/job-board/{token}",
        ),
        (
            "lever",
            "https://api.lever.co"
            f"/v0/postings/{token}?mode=json",
        ),
        # Last because it is the only one that answers 200 for a
        # company that does not exist, with an empty page of results.
        # That costs nothing here -- no jobs means no candidate -- but
        # it means a SmartRecruiters 200 is not evidence of anything.
        (
            "smartrecruiters",
            "https://api.smartrecruiters.com"
            f"/v1/companies/{token}/postings?limit=100",
        ),
    ]


# ----------------------------------------------------------------------
# robots.txt
# ----------------------------------------------------------------------
#
# Eightfold tenants live on the company's own careers domain, which is
# the company's to permit or refuse, so nothing is registered there
# without asking robots.txt first.
#
# Python's own urllib.robotparser cannot be used for this. It applies the
# first rule that matches, and every Eightfold tenant publishes the same
# template -- "Disallow: /" followed by "Allow: /api/pcsx" -- so the
# standard library answers "disallowed" for the one route the company has
# explicitly opened, and would have blocked Microsoft along with every
# other tenant. RFC 9309 is the other way round: the longest matching
# rule wins, and an Allow wins a tie.


def _fetch_robots(
    host: str,
    *,
    opener=urllib.request.urlopen,
) -> str | None:
    """Return a host's robots.txt, "" when it has none, None when
    unreachable.

    The three answers mean different things under RFC 9309. A 4xx means
    there are no rules, so everything is allowed ("" here). A 5xx or a
    network failure means the rules could not be read, and a crawler
    must then assume complete disallow (None here).
    """

    request = urllib.request.Request(
        f"https://{host}/robots.txt",
        headers={
            "User-Agent": USER_AGENT,
        },
    )

    try:
        with opener(
            request,
            timeout=TIMEOUT_SECONDS,
        ) as response:
            if response.status == 200:
                return response.read(
                    PAGE_READ_BYTES
                ).decode(
                    "utf-8",
                    "replace",
                )

            if 400 <= response.status < 500:
                return ""

            return None
    except urllib.error.HTTPError as error:
        if 400 <= error.code < 500:
            return ""

        return None
    except Exception:
        return None


def _robots_groups(
    text: str,
) -> dict[str, list[tuple[bool, str]]]:
    """Parse robots.txt into user-agent -> [(allowed, pattern), ...].

    Consecutive user-agent lines share the rules that follow them; a
    user-agent line after a rule starts a new group.
    """

    groups: dict[str, list[tuple[bool, str]]] = {}

    agents: list[str] = []

    in_rules = False

    for raw in text.splitlines():
        line = raw.split(
            "#",
            1,
        )[0].strip()

        if ":" not in line:
            continue

        key, value = line.split(
            ":",
            1,
        )

        key = key.strip().lower()

        value = value.strip()

        if key == "user-agent":
            if in_rules:
                agents = []
                in_rules = False

            agents.append(
                value.lower()
            )

            groups.setdefault(
                value.lower(),
                [],
            )
        elif key in (
            "allow",
            "disallow",
        ):
            in_rules = True

            for agent in agents:
                groups[agent].append(
                    (
                        key == "allow",
                        value,
                    )
                )

    return groups


def _robots_match(
    pattern: str,
    target: str,
) -> bool:
    """Whether a robots.txt path pattern matches a path, per RFC 9309:
    "*" is any run of characters and a trailing "$" anchors the end."""

    anchored = pattern.endswith(
        "$"
    )

    body = (
        pattern[:-1]
        if anchored
        else pattern
    )

    regex = "^" + "".join(
        ".*"
        if character == "*"
        else re.escape(
            character
        )
        for character in body
    ) + (
        "$"
        if anchored
        else ""
    )

    return re.match(
        regex,
        target,
    ) is not None


def robots_allows(
    robots_text: str | None,
    url: str,
    *,
    user_agent: str = USER_AGENT,
) -> bool:
    """Whether robots.txt lets this user agent fetch this URL.

    None -- robots.txt could not be read -- is a refusal, as RFC 9309
    requires. "" is a host with no rules. Otherwise the group naming
    this agent's product token is used if there is one, else "*", and
    within it the longest matching rule decides, an Allow winning a tie.
    """

    if robots_text is None:
        return False

    groups = _robots_groups(
        robots_text
    )

    token = user_agent.split(
        "/",
        1,
    )[0].strip().lower()

    if token in groups:
        rules = groups[token]
    else:
        rules = groups.get(
            "*",
            [],
        )

    parts = urlsplit(
        url
    )

    target = (parts.path or "/") + (
        f"?{parts.query}"
        if parts.query
        else ""
    )

    best_length = -1

    best_allowed = True

    for allowed, pattern in rules:
        # An empty Disallow is the old way of saying "nothing is off
        # limits"; it is not a rule that matches everything.
        if not pattern:
            continue

        if not _robots_match(
            pattern,
            target,
        ):
            continue

        if len(pattern) > best_length or (
            len(pattern) == best_length
            and allowed
        ):
            best_length = len(
                pattern
            )

            best_allowed = allowed

    return best_allowed


# Eightfold serves each tenant from a host the company chooses --
# apply.careers.microsoft.com, jobs.amdocs.com -- or from a subdomain of
# eightfold.ai. There is no token in a URL to guess from, which is why
# the token-based search above never found one: every company on
# Eightfold came back "no board found", indistinguishable from a
# careers page ACE genuinely cannot read.
#
# Microsoft was one. Its board is readable by the PCSX adapter ACE
# already had, and robots.txt allows /api/pcsx outright, but nothing
# ever asked. A Software Engineering II role it posted on 15 September
# reached the queue on 4 October, nineteen days late, and only then
# because a curated feed had got round to listing it.
EIGHTFOLD_HOSTS = (
    "apply.careers.{domain}",
    "careers.{domain}",
    "jobs.{domain}",
    "{slug}.eightfold.ai",
)

# Only the first couple of domain guesses. The rest are TLD variations
# that almost never host a careers subdomain, and each costs a request
# per host per route.
EIGHTFOLD_DOMAIN_GUESSES = 2


def find_eightfold_board(
    company: str,
    domains: list[str],
    *,
    fetch=_fetch_json,
    fetch_robots=_fetch_robots,
) -> BoardCandidate | None:
    """Look for this company's Eightfold board, PCSX or classic.

    A hit needs real postings, not just a 200: a tenant that answers
    with an empty list has told ACE nothing about whose board it is.
    The host sitting on the company's own domain is the evidence of
    ownership for the first three patterns; for the eightfold.ai
    subdomain it is that the tenant answers a search scoped to that
    company's domain.
    """

    for domain in list(
        domains
    )[:EIGHTFOLD_DOMAIN_GUESSES]:
        slug = domain.split(
            "."
        )[0]

        for pattern in EIGHTFOLD_HOSTS:
            host = pattern.format(
                domain=domain,
                slug=slug,
            )

            # Asked once per host, before either route. A host whose
            # robots.txt cannot be read at all is skipped outright,
            # which also spares the two API requests on the many guessed
            # hosts that do not exist.
            robots = fetch_robots(
                host
            )

            if robots is None:
                continue

            search_url = (
                f"https://{host}/api/pcsx/search"
                f"?domain={domain}&query=&start=0"
            )

            payload = (
                fetch(
                    search_url
                )
                if robots_allows(
                    robots,
                    search_url,
                )
                else None
            )

            data = (
                payload.get("data")
                if isinstance(payload, dict)
                else None
            )

            positions = (
                data.get("positions")
                if isinstance(data, dict)
                else None
            )

            if positions:
                return BoardCandidate(
                    company=company,
                    source_type="eightfold_pcsx",
                    source_account=domain,
                    job_count=int(
                        data.get("count")
                        or len(positions)
                    ),
                    evidence=(
                        f"Eightfold board at {host} "
                        f"answers for {domain}"
                    ),
                    source_host=host,
                )

            classic_url = (
                f"https://{host}/api/apply/v2/jobs"
                f"?domain={domain}&start=0&num=10"
            )

            payload = (
                fetch(
                    classic_url
                )
                if robots_allows(
                    robots,
                    classic_url,
                )
                else None
            )

            positions = (
                payload.get("positions")
                if isinstance(payload, dict)
                else None
            )

            if positions:
                return BoardCandidate(
                    company=company,
                    source_type="eightfold",
                    source_account=domain,
                    job_count=int(
                        payload.get("count")
                        or len(positions)
                    ),
                    evidence=(
                        f"Eightfold board at {host} "
                        f"answers for {domain}"
                    ),
                    source_host=host,
                )

    return None


def _jobs_from(
    payload,
) -> list[dict]:
    """Normalise the three response shapes into a list of jobs."""

    if isinstance(
        payload,
        list,
    ):
        return [
            item
            for item in payload
            if isinstance(
                item,
                dict,
            )
        ]

    if isinstance(
        payload,
        dict,
    ):
        for key in (
            "jobs",
            # SmartRecruiters pages its postings under "content".
            "content",
            # Workday's careers API, which answers a POST.
            "jobPostings",
        ):
            jobs = payload.get(
                key
            )

            if isinstance(
                jobs,
                list,
            ):
                return [
                    item
                    for item in jobs
                    if isinstance(
                        item,
                        dict,
                    )
                ]

    return []


def board_metadata_name(
    *,
    source_type: str,
    token: str,
    fetch=_fetch_json,
) -> str | None:
    """Return the name the board declares for itself.

    This is the only non-circular evidence available. A Greenhouse job's
    ``absolute_url`` is ``boards.greenhouse.io/<token>/...``, so
    checking it for a token derived from the company name proves
    nothing except that the guess was consistent with itself. The board
    metadata is written by the employer.

    Only Greenhouse publishes it. Ashby and Lever are verified from
    posting text instead, which is weaker and is labelled as such.
    """

    if source_type != "greenhouse":
        return None

    payload = fetch(
        "https://boards-api.greenhouse.io"
        f"/v1/boards/{token}"
    )

    if not isinstance(
        payload,
        dict,
    ):
        return None

    name = payload.get(
        "name"
    )

    return (
        name
        if isinstance(
            name,
            str,
        )
        else None
    )


# Statuses that mean "this site answered, and refused". A refusal is a
# permanent, deliberate state and reads nothing like a domain that does
# not resolve -- but both arrive here as an empty string, so the two
# were reported identically. A company that blocks automated access was
# told to go look for a different domain, which does not exist.
REFUSAL_STATUSES = frozenset(
    {
        401,
        403,
        429,
    }
)


def refuses_automation(
    url: str,
) -> bool:
    """Whether this URL answers, and answers with a refusal.

    Called only on the failure path, where the alternative is telling
    the user nothing answered at all. One extra request buys the
    difference between "look harder" and "this will never work".
    """

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
        },
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=TIMEOUT_SECONDS,
        ) as response:
            return (
                response.status
                in REFUSAL_STATUSES
            )
    except urllib.error.HTTPError as error:
        return (
            error.code
            in REFUSAL_STATUSES
        )
    except Exception:
        return False


def _fetch_text(
    url: str,
) -> str:
    """Return a page's HTML, or empty when it does not answer."""

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
        },
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=TIMEOUT_SECONDS,
        ) as response:
            if response.status != 200:
                return ""

            return response.read(
                PAGE_READ_BYTES
            ).decode(
                "utf-8",
                "replace",
            )
    except Exception:
        return ""


# Ashby and Lever publish no board metadata, but both put the employer
# in the board page's title: "Ramp Jobs", "Wealthfront". Written by the
# employer and not derived from the token, so it is real evidence.
BOARD_PAGE_URLS = {
    "ashby": "https://jobs.ashbyhq.com/{token}",
    "lever": "https://jobs.lever.co/{token}",
}

_TITLE = re.compile(
    r"<title[^>]*>([^<]{1,120})",
    re.IGNORECASE,
)

_TITLE_NOISE = re.compile(
    r"\b(jobs?|careers?|openings?|"
    r"job\s*board|hiring|open\s*roles?)\b",
    re.IGNORECASE,
)


def board_page_name(
    *,
    source_type: str,
    token: str,
    fetch_text=_fetch_text,
) -> str | None:
    """Return the employer named in a board page's title."""

    template = BOARD_PAGE_URLS.get(
        source_type
    )

    if template is None:
        return None

    match = _TITLE.search(
        fetch_text(
            template.format(
                token=token
            )
        )
    )

    if match is None:
        return None

    return _TITLE_NOISE.sub(
        " ",
        match.group(
            1
        ),
    ).strip() or None


_PUNCT = re.compile(
    r"[^a-z0-9]+"
)


def _unstripped(
    name: str,
) -> str:
    """Lowercase a name without dropping any of its words.

    normalise_company exists to make two spellings of one company
    compare equal, and does it by deleting the words companies vary on
    -- Inc, Labs, Technologies. That is right for asking "have we
    reached this company" and wrong for asking "is this posting about
    this company", where the deleted word is often the only thing
    separating two employers.
    """

    return _PUNCT.sub(
        " ",
        (
            name or ""
        ).lower(),
    ).strip()


def posting_company_name(
    jobs: list[dict],
) -> str | None:
    """Return the employer a SmartRecruiters posting names.

    Every posting carries ``company.name`` written by the employer, so
    this is the same quality of evidence as Greenhouse's board
    metadata rather than the weaker read of posting prose.
    """

    for job in jobs[
        :VERIFY_SAMPLE
    ]:
        company = job.get(
            "company"
        )

        if not isinstance(
            company,
            dict,
        ):
            continue

        name = company.get(
            "name"
        )

        if isinstance(
            name,
            str,
        ) and name.strip():
            return name.strip()

    return None


# Titles that are somebody trying the software out, not a job.
#
# Written to need more than the word "test", because "Test
# Infrastructure Engineer" and "SDET - Test Automation" are real roles
# and refusing those would be worse than the problem. What these match
# is test data: "Test UAT", "Rene's Test Job", "Test Job 2".
_PLACEHOLDER_TITLE = re.compile(
    r"\b(?:uat|sandbox|dummy|placeholder|"
    r"do not apply)\b"
    r"|\btest\s+job\b"
    r"|\btest\s*\d*\s*$",
    re.IGNORECASE,
)


def looks_like_a_sandbox(
    jobs: list[dict],
) -> bool:
    """Is every posting on this board somebody testing the software?

    SmartRecruiters' ``uber`` board holds one posting, "Test UAT", and
    its ``bigcommerce`` board holds "Rene's Test Job" and "Test Job 2".
    Both declare the right employer, so every name check passes them,
    and subscribing to either would make the coverage page report a
    company as reached while ACE saw nothing real from them -- the
    number lying, which is the one thing that page exists to stop.

    All of them, not any of them: a real board with a test posting
    left on it is still a real board.
    """

    titles = [
        title
        for job in jobs
        for title in (
            job.get(
                "title"
            )
            or job.get(
                "name"
            )
            or "",
        )
        if title
    ]

    if not titles:
        return False

    return all(
        _PLACEHOLDER_TITLE.search(
            title
        )
        for title in titles
    )


def board_belongs_to(
    *,
    company: str,
    source_type: str,
    token: str,
    jobs: list[dict],
    source_host: str | None = None,
    fetch=_fetch_json,
    fetch_text=_fetch_text,
) -> str | None:
    """Return why this board is the company's, or None if unproven.

    A token matching is not evidence, and neither is a URL built from
    that token. The board has to name the company somewhere the
    employer wrote it.

    Returning None is the safe answer. An unverified board is dropped
    rather than guessed at, because a wrong subscription fills the
    queue with another employer's jobs under a name the user
    recognises, which is harder to notice than a gap.
    """

    key = normalise_company(
        company
    )

    if not key:
        return None

    if looks_like_a_sandbox(
        jobs
    ):
        return None

    # Checked by hand once and found to be a different company of the
    # same name. Nothing readable distinguishes them, so the finding
    # is recorded rather than re-derived.
    if is_namesake(
        source_type,
        token,
    ):
        return None

    if shared_board_reason(source_type, token) or staging_host_reason(source_type, token, source_host):
        return None

    evidence = read_board_evidence(
        source_type, token, source_host=source_host, fetch=fetch, fetch_text=fetch_text, jobs=jobs,
    )
    identity = resolve_employer(
        company, evidence, source_type=source_type, account=token,
        titles=[job.get("title") or job.get("name") or "" for job in jobs],
    )
    if identity.state == "shared":
        return None
    if evidence.owner or evidence.employers:
        # A board naming a different employer cannot be rescued by a
        # customer mention, substring, initialism or subsidiary name.
        if identity.company and name_keys(company) & name_keys(identity.company):
            declared = evidence.owner or evidence.employers[0]
            label = "board page titled" if evidence.basis == "The board's own page." else "board declares itself"
            return f"{label} {declared!r}"
        return None
    if evidence.shared:
        return None

    # No metadata endpoint. Fall back to the employer's own words in a
    # posting, which is the weakest evidence here and is held to the
    # strictest form of the name because of it.
    #
    # normalise_company drops "Labs", "Technologies" and the like, so
    # "Astera Labs" reduces to "astera" -- and the Astera Institute, a
    # private research foundation, writes "ABOUT ASTERA" at the top of
    # every posting. That board passed this check and was proposed as
    # Astera Labs, the semiconductor company. It is the same failure
    # as Aurora Labs against Aurora Innovation, one tier down.
    #
    # So prose is matched against the whole name, suffixes and all. A
    # board belonging to Astera Labs says "Astera Labs" somewhere; a
    # foundation called Astera does not.
    full = _unstripped(
        company
    )

    if not full:
        return None

    for job in jobs[
        :VERIFY_SAMPLE
    ]:
        for field in (
            "descriptionPlain",
            "text",
            "title",
            "department",
        ):
            value = job.get(
                field
            )

            if not isinstance(
                value,
                str,
            ):
                continue

            if full in _unstripped(
                value
            ):
                return (
                    "company named in "
                    f"posting {field}"
                )

    return None


# Where a careers page can point, ordered strongest first. The last
# entry matches any "for=" parameter at all, which is how a Greenhouse
# embed script is written, and is also the only one loose enough to
# match something that is not a board -- so it goes last, after every
# pattern that names its host.
_BOARD_PATTERNS = (
    (
        "greenhouse",
        r"boards\.greenhouse\.io/embed/"
        r"job_board\?for=([A-Za-z0-9_-]+)",
    ),
    (
        "greenhouse",
        r"(?:job-boards|boards)"
        r"\.greenhouse\.io/"
        r"([A-Za-z0-9_-]+)",
    ),
    (
        "lever",
        r"jobs\.lever\.co/([A-Za-z0-9_-]+)",
    ),
    (
        "ashby",
        r"jobs\.ashbyhq\.com/([A-Za-z0-9_-]+)",
    ),
    (
        "smartrecruiters",
        r"(?:careers|jobs)\.smartrecruiters\.com/"
        r"([A-Za-z0-9_-]+)",
    ),
    (
        "greenhouse",
        r"for=([A-Za-z0-9_-]+)",
    ),
)


# Workday is matched apart from the rest because its URL carries three
# separate facts -- tenant, data centre, site -- where the others carry
# one, and none of them can be derived from the others.
_WORKDAY = re.compile(
    r"([a-z0-9][a-z0-9-]*)\.(wd\d+)"
    r"\.myworkdayjobs\.com/([A-Za-z0-9_%./-]*)",
    re.IGNORECASE,
)

# Workday's second address for the same boards. Chewy's careers site
# (Phenom) links every apply button here --
# wd5.myworkdaysite.com/recruiting/chewy/External/job/... -- and the
# probe, reading only the first form, reported Chewy as hiring through
# an ATS ACE could not read, while its Workday board was one click away.
_WORKDAY_SITE = re.compile(
    r"(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}(?:-[A-Za-z]{2})?/)?"
    r"recruiting/([a-z0-9][a-z0-9-]*)/([A-Za-z0-9_%.-]+)",
    re.IGNORECASE,
)

# A locale Workday puts in front of the site name on some tenants:
# ".../en-US/Boston_Dynamics/..." is the Boston_Dynamics site, not a
# site called "en-US".
_LOCALE = re.compile(
    r"^[a-z]{2}([-_][A-Za-z]{2})?$",
)

_NOT_A_TOKEN = frozenset(
    {
        "embed",
        "job_board",
        "jobs",
        "careers",
        "wday",
    }
)


def _workday_ref(
    html: str,
) -> "BoardRef | None":
    """Read a Workday board out of a page.

    Workday cannot be guessed at all. The data-centre number is not
    derivable from anything -- Zendesk is on wd1, BigCommerce on wd12,
    NVIDIA on wd5 -- so a Workday board is reachable only if the
    employer published the URL somewhere ACE can read it.
    """

    match = _WORKDAY.search(
        html
    )

    if match is None:
        site_match = _WORKDAY_SITE.search(
            html
        )

        if site_match is None:
            return None

        tenant = site_match.group(
            2
        ).lower()

        site = site_match.group(
            3
        )

        if site.lower() in {"job", "jobs"}:
            return None

        return BoardRef(
            source_type="workday",
            token=f"{tenant}/{site}",
            source_host=(
                f"{tenant}.{site_match.group(1).lower()}"
                ".myworkdayjobs.com"
            ),
        )

    tenant = match.group(
        1
    ).lower()

    host = (
        f"{tenant}."
        f"{match.group(2).lower()}"
        ".myworkdayjobs.com"
    )

    segments = [
        segment
        for segment in match.group(
            3
        ).split(
            "/"
        )
        if segment
    ]

    while segments and _LOCALE.match(
        segments[0]
    ):
        segments = segments[1:]

    if not segments:
        return None

    return BoardRef(
        source_type="workday",
        token=(
            f"{tenant}/{segments[0]}"
        ),
        source_host=host,
    )


def _oracle_ref(
    match: "re.Match",
) -> "BoardRef":
    host = match.group(1).lower()

    return BoardRef(
        source_type="oracle_recruiting",
        token=f"{host}/{match.group(2)}",
        source_host=host,
    )


def _workable_ref(
    match: "re.Match",
) -> "BoardRef | None":
    account = match.group(1).lower()

    if account in {"api", "j", "careers"}:
        return None

    return BoardRef(
        source_type="workable",
        token=account,
        source_host="apply.workable.com",
    )


# Boards on platforms ACE reads whose links name the board outright.
# Thirty-three companies the probe reported as hiring "through Oracle
# Recruiting, which ACE has no adapter for", and twelve through Workable,
# were on platforms ACE had since learned to read.
_HOSTED_BOARD_PATTERNS = (
    (
        re.compile(
            r"([a-z0-9][a-z0-9.-]*\.oraclecloud\.com)/hcmUI/"
            r"CandidateExperience/[a-z]{2}(?:-[A-Za-z]{2})?/sites/"
            r"([A-Za-z0-9_-]+)",
            re.IGNORECASE,
        ),
        _oracle_ref,
    ),
    (
        re.compile(
            r"apply\.workable\.com/([a-z0-9][a-z0-9-]*)",
            re.IGNORECASE,
        ),
        _workable_ref,
    ),
)


def careers_page_token(
    html: str,
) -> "BoardRef | None":
    """Read the board a page points at.

    This is how a token nothing like the company name is found.
    Current's page embeds "current81" while "current" is a different
    employer's live board, so guessing cannot reach it and reading can.

    What comes back is only what the page said. Whose board it is, is
    a separate question, and every caller has to ask it.
    """

    for source_type, pattern in _BOARD_PATTERNS:
        match = re.search(
            pattern,
            html,
        )

        if match is None:
            continue

        token = match.group(
            1
        )

        if token.lower() in _NOT_A_TOKEN:
            continue

        return BoardRef(
            source_type=source_type,
            token=token,
        )

    for pattern, build in _HOSTED_BOARD_PATTERNS:
        match = pattern.search(
            html
        )

        if match is not None:
            ref = build(
                match
            )

            if ref is not None:
                return ref

    workday = _workday_ref(
        html
    )

    if workday is not None:
        return workday

    return _named_board_ref(
        html
    )


# Readers added since Chat 8 whose board keeps its own company record (a
# company-info answer, a page title, a feed name, a posting's employer). A
# careers page linking one of them is read like any other board (Chat 9,
# 2026-12-02: name search had found none of them).
_NAMED_BOARD_TYPES = frozenset(
    {
        "bamboohr",
        "rippling",
        "icims",
        "paylocity",
        "clearcompany",
        "teamtailor",
        "pinpoint",
        "jazzhr",
        "recruitee",
        # Chat 10 (DIS-09 part 3).
        "applicantpro",
        "careerplug",
        "trakstar",
        "applicantstack",
        "freshteam",
        "trinethire",
        "polymer",
    }
)

_LINK = re.compile(
    r"""href=["']([^"'#]{8,400})["']""",
    re.IGNORECASE,
)


def _named_board_ref(
    html: str,
) -> "BoardRef | None":
    """The first link on a page to a board of a reader added since Chat 8."""

    from backend.app.discovery.detector import detect_source_from_url

    for link in _LINK.findall(html or ""):
        if not link.lower().startswith(("http://", "https://")):
            continue
        found = detect_source_from_url(link)
        source_type = str(getattr(getattr(found, "source_type", None), "value", "")) if found else ""
        if source_type in _NAMED_BOARD_TYPES:
            return BoardRef(
                source_type=source_type,
                token=found.source_account,
                source_host=found.source_host or "",
            )

    return None


def _post_json(
    url: str,
    payload: dict,
):
    """POST JSON and return the decoded reply, or None.

    Workday's careers API is the one board ACE reads that will not
    answer a GET.
    """

    request = urllib.request.Request(
        url,
        data=json.dumps(
            payload
        ).encode(
            "utf-8"
        ),
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": (
                "application/json"
            ),
            "Accept": (
                "application/json"
            ),
        },
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=TIMEOUT_SECONDS,
        ) as response:
            if response.status != 200:
                return None

            return json.loads(
                response.read().decode(
                    "utf-8",
                    "replace",
                )
            )
    except Exception:
        return None


def board_jobs(
    ref: "BoardRef",
    *,
    fetch=_fetch_json,
    post=_post_json,
    fetch_text=None,
) -> list[dict]:
    """Return a sample of a board's postings, whatever ATS it is on."""

    if ref.source_type == "icims":
        # Its sitemap names every posting with its title (DIS-09).
        from backend.app.adapters.sitemap_jobs import parse_sitemap, site_for

        host = ref.source_host or ref.token
        site = site_for(host)
        markup = (fetch_text or _fetch_text)(site.sitemap) or ""
        return [{"id": item.external_id, "title": item.title, "url": item.url} for item in parse_sitemap(markup, site)]

    if ref.source_type in ("applicantpro", "careerplug", "trakstar", "applicantstack", "freshteam", "trinethire",
                           "polymer"):
        # Chat 10 readers: each reads its board page (Trakstar its feed) as text.
        import importlib

        rows = importlib.import_module(f"backend.app.adapters.{ref.source_type}").board_rows
        return rows(fetch_text or _fetch_text, ref.token)

    if ref.source_type == "recruitee":
        from backend.app.adapters.recruitee import board_rows as recruitee_rows

        return recruitee_rows(fetch, ref.token)

    if ref.source_type == "jazzhr":
        from backend.app.adapters.jazzhr import board_rows as jazzhr_rows

        return jazzhr_rows(fetch_text or _fetch_text, ref.token)

    if ref.source_type == "pinpoint":
        from backend.app.adapters.pinpoint import board_rows as pinpoint_rows

        return pinpoint_rows(fetch, ref.token)

    if ref.source_type == "teamtailor":
        from backend.app.adapters.teamtailor import board_rows as teamtailor_rows

        return teamtailor_rows(fetch_text or _fetch_text, ref.token)

    if ref.source_type == "clearcompany":
        from backend.app.adapters.clearcompany import board_rows

        return board_rows(fetch_text or _fetch_text, fetch, ref.token)

    if ref.source_type == "paylocity":
        from backend.app.adapters.paylocity import board_url, listed

        try:
            rows = listed((fetch_text or _fetch_text)(board_url(ref.token)) or "")
        except ValueError:
            return []
        return [{"id": str(row["JobId"]), "title": row.get("JobTitle")} for row in rows]

    if ref.source_type == "bamboohr":
        from backend.app.adapters.bamboohr import base_url

        body = fetch(base_url(ref.token) + "/list")
        found = body.get("result") if isinstance(body, dict) else None
        return [item for item in found or [] if isinstance(item, dict)]

    if ref.source_type == "rippling":
        from backend.app.adapters.rippling import list_url

        body = fetch(list_url(ref.token))
        return [item for item in body or [] if isinstance(item, dict)] if isinstance(body, list) else []

    if ref.source_type == "successfactors":
        # Its job feed is XML, read as text (DIS-08).
        from backend.app.adapters.successfactors import feed_url, sample

        host = ref.source_host or ref.token
        return sample((fetch_text or _fetch_text)(feed_url(host)) or "") if host else []

    if ref.source_type == 'gem':
        return _jobs_from(fetch(f'https://api.gem.com/job_board/v0/{ref.token}/job_posts/'))

    if ref.source_type == 'lever' and ref.source_host == 'jobs.eu.lever.co':
        return _jobs_from(fetch(f'https://api.eu.lever.co/v0/postings/{ref.token}?mode=json'))

    if ref.source_type == "oracle_recruiting":
        host, _, site = ref.token.partition(
            "/"
        )

        payload = fetch(
            # The postings come back only when asked for: without the
            # expand, Uber's board of 598 read as empty.
            f"https://{host}/hcmRestApi/resources/latest/"
            "recruitingCEJobRequisitions?onlyData=true"
            "&expand=requisitionList&finder="
            f"findReqs;siteNumber={site},limit=25,offset=0"
        )

        items = (
            payload.get("items")
            if isinstance(payload, dict)
            else None
        ) or [{}]

        found = items[0].get(
            "requisitionList"
        ) if isinstance(items[0], dict) else None

        return [
            item
            for item in found or []
            if isinstance(item, dict)
        ]

    if ref.source_type == "workable":
        payload = post(
            f"https://apply.workable.com/api/v3/accounts/"
            f"{ref.token}/jobs",
            {
                "query": "",
                "location": [],
                "department": [],
                "worktype": [],
                "remote": [],
            },
        )

        found = (
            payload.get("results")
            if isinstance(payload, dict)
            else None
        )

        return [
            item
            for item in found or []
            if isinstance(item, dict)
        ]

    if ref.source_type == "workday":
        tenant, _, site = ref.token.partition(
            "/"
        )

        if not (
            tenant
            and site
            and ref.source_host
        ):
            return []

        return _jobs_from(
            post(
                f"https://{ref.source_host}"
                # The job API names the tenant with underscores.
                f"/wday/cxs/{tenant.replace('-', '_')}/{site}/jobs",
                {
                    "appliedFacets": {},
                    "limit": 20,
                    "offset": 0,
                    "searchText": "",
                },
            )
        )

    endpoint = dict(
        board_endpoints(
            ref.token
        )
    ).get(
        ref.source_type
    )

    if endpoint is None:
        return []

    return _jobs_from(
        fetch(
            endpoint
        )
    )


def workday_belongs_to(
    *,
    company: str,
    token: str,
) -> str | None:
    """Return why a Workday board is this company's, or None.

    Workday publishes no employer name anywhere ACE can read: no board
    metadata, no title worth trusting, and postings that never name the
    company. The only fact available is the tenant, which the employer
    chose and which sits in a hostname they control.

    So the rule is narrow on purpose: the whole tenant has to be the
    company's own name, with only legal endings and punctuation removed.
    A prefix cannot prove a subsidiary or alias. That refuses boards that really are theirs --
    a tenant abbreviated past recognition is unreachable by this route
    -- and it also refuses the failure that made the rule necessary.
    Sana Labs' careers page links Workday's own tenant, because they
    run their hiring on Workday the product; a route that believed the
    link would have subscribed ACE to Workday Inc's vacancies under the
    name "Sana Labs".
    """

    if is_namesake(
        "workday",
        token,
    ):
        return None

    tenant = re.sub(r"[^a-z0-9]", "", token.partition("/")[0].casefold())
    if len(tenant) >= 3 and tenant in name_keys(company):
        return f"Workday tenant {tenant!r} is the company's own"
    return None


def find_board(
    company: str,
    *,
    fetch=_fetch_json,
    fetch_text=_fetch_text,
) -> BoardCandidate | None:
    """Return a verified board for a company, or None.

    None means "not found by this method", never "no board exists".
    The careers-page route finds tokens this one cannot.
    """

    for token in token_guesses(
        company
    ):
        for source_type, url in board_endpoints(
            token
        ):
            payload = fetch(
                url
            )

            jobs = _jobs_from(
                payload
            )

            if not jobs:
                continue

            evidence = board_belongs_to(
                company=company,
                source_type=source_type,
                token=token,
                jobs=jobs,
                fetch=fetch,
                fetch_text=fetch_text,
            )

            if evidence is None:
                # The board is real and someone else's, or it is
                # theirs and says so nowhere ACE can check. Either way
                # it is not safe to subscribe to.
                continue

            return BoardCandidate(
                company=company,
                source_type=source_type,
                source_account=token,
                job_count=len(
                    jobs
                ),
                evidence=evidence,
            )

    return None

# Words that describe what a company does rather than name it, and so
# are worth dropping when guessing at a domain: Clay Labs is clay.com,
# Bolt Financial is bolt.com. Only ever used to make an extra guess --
# never to decide that two names are the same company.
_DOMAIN_FILLER = frozenset(
    {
        "labs",
        "technologies",
        "technology",
        "systems",
        "industries",
        "aviation",
        "aerospace",
        "robotics",
        "financial",
        "trading",
        "capital",
        "analytics",
        "innovation",
        "health",
        "space",
        "defense",
        "bank",
        "trust",
        "internet",
        "associates",
        "group",
        "inc",
        "the",
    }
)


# Finding the company's own site, before reading anything off it.
#
# The old route guessed "<name>.com/careers" and read whatever
# answered. What answered was often somebody else: "Adept" landed on
# Omron's robotics division, "Beta Technologies" on an unrelated
# software firm, "Chime" on a squatted .ai. Every one of those pages
# was then searched for a board to subscribe the user to.
#
# Nothing bad reached the database, because the board is verified
# afterwards against the employer's own name. But searching the wrong
# company's website for the right company's board is not a search, and
# the one failure it cannot catch is the one where the wrong page
# happens to link a board that passes -- which is how ACE came to poll
# Aurora Labs for a user who wanted Aurora Innovation.
#
# So the site is established first, and only a site that says it is
# this company is read.
CAREERS_DOMAIN_SUFFIXES = (
    ".com",
    ".ai",
    ".io",
    ".co",
    ".dev",
    ".tech",
    ".net",
    ".org",
)

CAREERS_PATHS = (
    "/careers",
    "/jobs",
    "/careers/",
    "/company/careers",
    "/about/careers",
    "/careers/open-roles",
    "/en/careers",
)

def domain_candidates(
    company: str,
) -> list[str]:
    """Return hostnames this company might publish under."""

    lowered = (
        company or ""
    ).strip().lower()

    if not lowered:
        return []

    hosts: list[str] = []

    # "Bill.com", "Copy.ai", "Monday.com" carry their own domain, and
    # flattening them to "billcom.com" reaches a different site.
    if "." in lowered and " " not in lowered:
        hosts.append(
            lowered
        )

    words = [
        word
        for word in re.split(
            r"[^a-z0-9]+",
            lowered,
        )
        if word
    ]

    if not words:
        return hosts

    bases = [
        "".join(
            words
        )
    ]

    kept = [
        word
        for word in words
        if word not in _DOMAIN_FILLER
    ]

    if kept and kept != words:
        bases.append(
            "".join(
                kept
            )
        )

    if len(
        kept
    ) > 1 and len(
        kept[0]
    ) >= 4:
        bases.append(
            kept[0]
        )

    for base in bases:
        if len(
            base
        ) < 3:
            continue

        for suffix in CAREERS_DOMAIN_SUFFIXES:
            hosts.append(
                base + suffix
            )

    seen: set[str] = set()

    return [
        host
        for host in hosts
        if not (
            host in seen
            or seen.add(
                host
            )
        )
    ]


_OG_SITE_NAME = (
    re.compile(
        r"og:site_name[^>]*content="
        r"[\"\']([^\"\']{1,80})",
        re.IGNORECASE,
    ),
    re.compile(
        r"content=[\"\']([^\"\']{1,80})"
        r"[\"\'][^>]*og:site_name",
        re.IGNORECASE,
    ),
)


def leading_word(
    company: str,
) -> str:
    """Return the word this company is actually known by.

    "Column" out of "Column Bank", "Chainalysis" out of "Chainalysis".
    Short words and words that describe an industry rather than name a
    company are skipped, because those are what make a name match the
    wrong employer.
    """

    return next(
        (
            word
            for word in normalise_company(
                company
            ).split()
            if len(
                word
            ) >= 4
            and word not in _DOMAIN_FILLER
        ),
        "",
    )


def _claimed_names(
    html: str,
) -> list[str]:
    """Return the names a page publishes for itself."""

    claims: list[str] = []

    for pattern in _OG_SITE_NAME:
        match = pattern.search(
            html
        )

        if match:
            claims.append(
                match.group(
                    1
                )
            )

    title = _TITLE.search(
        html
    )

    if title:
        claims.append(
            title.group(
                1
            )
        )

    return claims


def page_names_company(
    company: str,
    html: str,
) -> bool:
    """Does this page say it belongs to this company?

    Deliberately a containment test rather than the equality used on a
    board. A careers page is titled "Life at Canva" or "Careers |
    Chainalysis", and demanding the exact name would reject almost all
    of them. It is not evidence about whose board was found: whatever
    is read here is still verified afterwards against a name the
    employer wrote.

    The hostname is not consulted, and that is the point. Discovery
    guesses the hostname from the company name, so a host that
    contains the name proves only that the guess was consistent with
    itself -- the same circularity that makes a Greenhouse job's own
    URL useless as evidence about the board.
    """

    key = normalise_company(
        company
    ).replace(
        " ",
        "",
    )

    if len(
        key
    ) < 3:
        return False

    # Column Bank publishes at column.com under the name "Column", and
    # demanding the whole name there rejected the right site.
    lead = leading_word(
        company
    )

    for claim in _claimed_names(
        html
    ):
        claimed = normalise_company(
            claim
        )

        if key in claimed.replace(
            " ",
            "",
        ):
            return True

        if lead and lead in claimed.split():
            return True

    return False


# A domain someone is selling, rather than a company using it.
#
# These defeat the site check in the one way it cannot see coming:
# the page's title is the domain itself, so it contains the company's
# name and reads as a positive identification. worldlabs.com is titled
# "WORLDLABS.COM | Strategic-Grade domain names for established
# businesses and funds", which counted as finding World Labs -- and
# because finding their site ends the search, it cost the real one at
# worldlabs.ai, whose careers page links an Ashby board in plain HTML.
#
# Written to need selling language, not the word "domain", so that a
# registrar or a hosting company describing its own product is not
# mistaken for a parking page.
_PARKED_DOMAIN = re.compile(
    r"\bdomain(?:\s+name)?s?\b[^.]{0,40}\bfor sale\b"
    r"|\bbuy this domain\b"
    r"|\bthis domain (?:is|may be) for sale\b"
    r"|\bpremium domains?\b"
    r"|\bdomain (?:broker|marketplace|names for)\b"
    r"|\bmake an offer\b[^.]{0,40}\bdomain\b"
    r"|\bparked (?:free )?(?:at|by)\b",
    re.IGNORECASE,
)


def looks_like_a_parked_domain(
    html: str,
) -> bool:
    """Is this a domain for sale rather than a company's website?"""

    return bool(
        _PARKED_DOMAIN.search(
            html[
                :40_000
            ]
        )
    )


def page_claims_another_company(
    company: str,
    html: str,
) -> bool:
    """Does this page say, in the employer's own words, that it is
    somebody else's?

    This is the gate, rather than page_names_company, because the two
    questions are not opposites. A page with no title and no
    og:site_name names nobody; it is not evidence that the site is the
    wrong one, and rejecting it would lose careers pages that are a
    bare list of links.

    What is worth rejecting is a page that positively names another
    employer. Guessing "<name>.com" put "Adept" on Omron's robotics
    division and "Beta Technologies" on an unrelated software firm,
    and both of those pages were then searched for a board to
    subscribe the user to.
    """

    claims = _claimed_names(
        html
    )

    if not claims:
        return False

    return not page_names_company(
        company,
        html,
    )


# How many pages of one site to read before giving up on it. A cap,
# not a target: most sites answer on the landing page or the first
# careers link, and the rest are not worth crawling.
MAX_PAGES_PER_SITE = 10

# And how many across every domain guessed for one company.
#
# Without this the worst case is the product of two caps -- eight
# candidate domains times ten pages each, every one of them allowed a
# full timeout -- which is several minutes spent on a single company
# that has no findable board, while the ones that do wait behind it.
# A sweep of the curated list has to finish in an afternoon to be run
# at all, so the budget is per company rather than per site.
MAX_PAGES_PER_COMPANY = 24

_CAREERS_LINK = re.compile(
    r"""href=["\']([^"\']{1,200})["\']""",
    re.IGNORECASE,
)

_CAREERS_WORD = re.compile(
    r"career|/jobs|join-us|joinus|"
    r"work-with-us|open-roles|hiring",
    re.IGNORECASE,
)


def _pages_to_read(
    root: str,
    host: str,
    landing: str,
) -> list[str]:
    """Return the pages of a verified site worth reading, in order.

    Guessing paths finds a careers page only when it sits where the
    guess expects. Zendesk publishes at /company/careers, Canva at a
    separate domain, Cadence under a locale prefix. The site's own
    navigation already says where it is, so that is read first and the
    guesses are the fallback.
    """

    urls = [
        root
    ]

    for match in _CAREERS_LINK.finditer(
        landing
    ):
        href = match.group(
            1
        )

        if not _CAREERS_WORD.search(
            href
        ):
            continue

        if href.startswith(
            "http"
        ):
            urls.append(
                href
            )
        elif href.startswith(
            "/"
        ):
            urls.append(
                root + href
            )

    urls.extend(
        root + path
        for path in CAREERS_PATHS
    )

    urls.extend(
        (
            f"https://careers.{host}",
            f"https://jobs.{host}",
        )
    )

    seen: set[str] = set()

    return [
        url
        for url in urls
        if not (
            url in seen
            or seen.add(
                url
            )
        )
    ][
        :MAX_PAGES_PER_SITE
    ]


def linked_board_belongs_to(
    *,
    company: str,
    source_type: str,
    token: str,
    fetch=_fetch_json,
    fetch_text=_fetch_text,
) -> str | None:
    """Return why a board linked from the company's own site is theirs.

    Weaker than board_belongs_to on purpose, and only ever reachable
    from a page already confirmed to belong to this company. Column
    Bank's careers page links an Ashby board that titles itself
    "Column"; that is not their full name, so the strict check refuses
    it, and refusing was costing a real board on the strength of a
    word the employer simply does not print.

    What is not relaxed is the part that matters. The board still has
    to name a company, and that name still has to be recognisably this
    one. A page linking somebody else's board -- Sana Labs link
    Workday's, because they are a Workday customer -- names a company
    that shares nothing with the employer, and is still refused.
    """

    if is_namesake(
        source_type,
        token,
    ):
        return None

    lead = leading_word(
        company
    )

    if not lead:
        return None

    declared = board_metadata_name(
        source_type=source_type,
        token=token,
        fetch=fetch,
    ) or board_page_name(
        source_type=source_type,
        token=token,
        fetch_text=fetch_text,
    )

    if not declared:
        return None

    if lead not in normalise_company(
        declared
    ).split():
        return None

    return (
        "linked from the company's own "
        "careers page, and the board "
        f"declares itself {declared!r}"
    )


def candidate_for_token(
    company: str,
    token: str,
    *,
    fetch=_fetch_json,
    fetch_text=_fetch_text,
) -> BoardCandidate | None:
    """Return a verified board for one exact token, or None."""

    for source_type, url in board_endpoints(
        token
    ):
        jobs = _jobs_from(
            fetch(
                url
            )
        )

        if not jobs:
            continue

        evidence = board_belongs_to(
            company=company,
            source_type=source_type,
            token=token,
            jobs=jobs,
            fetch=fetch,
            fetch_text=fetch_text,
        )

        if evidence is None:
            continue

        return BoardCandidate(
            company=company,
            source_type=source_type,
            source_account=token,
            job_count=len(
                jobs
            ),
            evidence=evidence,
        )

    return None


# A link to a careers site's own job search: Phenom's "search-results",
# and the usual spellings elsewhere.
_JOB_SEARCH_LINK = re.compile(
    r'href="(https?://[^"]*(?:search-results|job-search|search-jobs|'
    r'jobs/search|/jobs\?)[^"]*)"',
    re.IGNORECASE,
)


_RELATIVE_JOB_SEARCH_LINK = re.compile(
    r'href="((?!https?:|//|#|mailto:)[^"]*(?:search-results|job-search|'
    r'search-jobs|jobs/search)[^"]*)"',
    re.IGNORECASE,
)

# Where a page says it lives. A careers page is usually reached through a
# redirect, so the URL it was fetched from is no base for its relative
# links; Phenom pages state their own ("baseUrl"), and most pages carry
# a canonical link.
_PAGE_BASE = (
    re.compile(
        r'"baseUrl"\s*:\s*"(https?://[^"]+)"',
    ),
    re.compile(
        r'<link[^>]+rel="canonical"[^>]+href="(https?://[^"]+)"',
        re.IGNORECASE,
    ),
)


def _job_search_link(
    html: str,
) -> str | None:
    """The page's own link to its job search, if it has one.

    An absolute link first. A relative one only against the base the
    page states for itself: Cisco's careers home links its job search
    as plain "search-results", and the board is named only there.
    """

    match = _JOB_SEARCH_LINK.search(
        html
    )

    if match is not None:
        return match.group(1)

    relative = _RELATIVE_JOB_SEARCH_LINK.search(
        html
    )

    if relative is None:
        return None

    for pattern in _PAGE_BASE:
        base = pattern.search(
            html
        )

        if base is not None:
            return urllib.parse.urljoin(
                base.group(1),
                relative.group(1),
            )

    return None


def page_board_ref(
    company: str,
    html: str,
    *,
    fetch_text,
    budget: int,
) -> "tuple[BoardRef | None, int]":
    """The board a careers page points at, and the pages that cost.

    A careers home page often names no board while the job search it
    links to does: Chewy's home page has no Workday link, and its search
    results carry one on every apply button. So when the page names
    nothing, its own job-search link is read, one level deeper, if the
    budget allows. Shared by discovery and diagnosis so the two cannot
    drift apart again -- diagnosis had its own copy of this walk, and so
    went on reporting Chewy as Phenom after discovery could read it.
    """

    ref = careers_page_token(
        html
    )

    if ref is not None or budget <= 0:
        return ref, 0

    deeper = _job_search_link(
        html
    )

    if deeper is None:
        return None, 0

    deeper_html = fetch_text(
        deeper
    )

    if not deeper_html or page_claims_another_company(
        company,
        deeper_html,
    ):
        return None, 1

    return careers_page_token(
        deeper_html
    ), 1


# Platforms whose links carry no company name to check: an Oracle site is
# "egug.fa.us2.oraclecloud.com/CX_1". A board on one of these counts as
# the company's because the company's own careers page links it -- a page
# that has already passed page_claims_another_company.
_LINKED_FROM_OWN_PAGE = frozenset(
    {
        "oracle_recruiting",
        "workable",
    }
)


def ref_belongs_to(
    *,
    company: str,
    ref: "BoardRef",
    jobs: list,
    fetch,
    fetch_text,
) -> str | None:
    """Evidence that a board read off a careers page is this company's.

    Shared by discovery and diagnosis, so the two cannot disagree about
    whose board it is.
    """

    if shared_board_reason(ref.source_type, ref.token) or staging_host_reason(ref.source_type, ref.token, ref.source_host):
        return None
    fetch = lru_cache(maxsize=8)(fetch) if fetch else (lambda url: None)
    fetch_text = lru_cache(maxsize=8)(fetch_text) if fetch_text else (lambda url: "")
    identity_evidence = read_board_evidence(
        ref.source_type, ref.token, source_host=ref.source_host,
        fetch=fetch, fetch_text=fetch_text, jobs=jobs,
    )
    resolved = resolve_employer(company, identity_evidence,
        source_type=ref.source_type, account=ref.token,
        titles=[job.get("title") or job.get("name") or "" for job in jobs])
    if resolved.state == "shared" or (identity_evidence.owner or identity_evidence.employers) and (
        not resolved.company or not name_keys(company) & name_keys(resolved.company)
    ):
        return None

    if ref.source_type == "workday":
        return workday_belongs_to(
            company=company,
            token=ref.token,
        )

    if ref.source_type in _LINKED_FROM_OWN_PAGE:
        return (
            f"{ref.source_type} board {ref.token!r} is linked from "
            "the company's own careers page"
        )

    if ref.source_type in _NAMED_BOARD_TYPES:
        # Its own record or its postings named this company (checked just
        # above); a board that names nobody is not taken on a link alone.
        named = identity_evidence.owner or ", ".join(identity_evidence.employers)
        if named:
            return (
                f"{ref.source_type} board {ref.token!r} names {named!r} "
                "and is linked from the company's own careers page"
            )
        return None

    return board_belongs_to(
        company=company,
        source_type=ref.source_type,
        token=ref.token,
        jobs=jobs,
        source_host=ref.source_host,
        fetch=fetch,
        fetch_text=fetch_text,
    ) or linked_board_belongs_to(
        company=company,
        source_type=ref.source_type,
        token=ref.token,
        fetch=fetch,
        fetch_text=fetch_text,
    )


def find_board_via_careers_page(
    company: str,
    *,
    fetch=_fetch_json,
    fetch_text=_fetch_text,
    post=_post_json,
) -> BoardCandidate | None:
    """Find a board by reading the token off the company's own page.

    This is the route for a token nothing like the company name.
    Sourcegraph's board is ``sourcegraph91`` and no guess derived from
    "Sourcegraph" reaches it; their careers page says so plainly. It is
    also the only route to a Workday board at all, because a Workday
    URL carries a data-centre number that is not derivable from
    anything: Zendesk is on wd1, BigCommerce on wd12, NVIDIA on wd5.

    The token is read, never trusted. Mistral's careers page links a
    ``jobs.ashbyhq.com/mistral`` board that returns 404, so a route
    that registered what it read would have subscribed ACE to nothing.
    Everything found here goes through the same verification as a
    guessed token: the board must answer, and it must identify itself
    as this employer.
    """

    budget = MAX_PAGES_PER_COMPANY

    for host in domain_candidates(
        company
    ):
        if budget <= 0:
            return None

        root = f"https://{host}"

        budget -= 1

        landing = fetch_text(
            root
        )

        if landing and (
            page_claims_another_company(
                company,
                landing,
            )
            or looks_like_a_parked_domain(
                landing
            )
        ):
            # Somebody else's site, or nobody's. Reading either for a
            # board would be searching the wrong company's website,
            # which is not a search.
            continue

        # Whether this site said, in so many words, that it is this
        # company. Not the same as having got past the check above:
        # a page that names nobody clears that check without
        # identifying anyone, and plenty of real careers pages are
        # exactly that. Only a positive identification means the
        # search is over.
        identified = bool(
            landing
        ) and page_names_company(
            company,
            landing,
        )

        for url in _pages_to_read(
            root,
            host,
            landing,
        ):
            if url != root:
                if budget <= 0:
                    break

                budget -= 1

            html = (
                landing
                if url == root
                else fetch_text(
                    url
                )
            )

            if not html:
                continue

            # Checked per page, not once per site. Plenty of companies
            # serve a bot-hostile landing page and a plain careers
            # page, so a root that does not answer must not cost the
            # site; and a careers page that turns out to be a
            # recruiter's or a partner's must not be read just because
            # the root was fine.
            if page_claims_another_company(
                company,
                html,
            ):
                continue

            identified = (
                identified
                or page_names_company(
                    company,
                    html,
                )
            )

            ref, spent = page_board_ref(
                company,
                html,
                fetch_text=fetch_text,
                budget=budget,
            )

            budget -= spent

            if ref is None:
                continue

            jobs = board_jobs(
                ref,
                fetch=fetch,
                post=post,
                fetch_text=fetch_text,
            )

            if not jobs:
                continue

            evidence = ref_belongs_to(
                company=company,
                ref=ref,
                jobs=jobs,
                fetch=fetch,
                fetch_text=fetch_text,
            )

            if evidence is None:
                continue

            return BoardCandidate(
                company=company,
                source_type=ref.source_type,
                source_account=ref.token,
                job_count=len(
                    jobs
                ),
                evidence=(
                    evidence
                    + ", found on "
                    + url
                ),
                source_host=ref.source_host,
            )

        # Some boards are named after the employer's domain rather
        # than their name. Kraken's live Ashby board is "kraken.com";
        # the one their careers page links is "kraken", a restricted
        # board with nothing public on it. Worth one request, and only
        # for a domain already confirmed to be this company's.
        if not landing:
            continue

        by_domain = candidate_for_token(
            company,
            host,
            fetch=fetch,
            fetch_text=fetch_text,
        )

        if by_domain is not None:
            return by_domain

        if identified:
            # Their site has been found and read, and it points at no
            # board ACE can verify. The remaining guesses are other
            # spellings of the same name, which at this point are more
            # likely to be a lookalike than a second site of theirs --
            # and reading a lookalike is how a wrong board gets found.
            return None

    return None


# An employer's own careers site, with no hiring platform ACE knows
# (DIS-19, owner approved 2026-12-06). Many large employers post every job
# on their own site, list them in a sitemap their robots.txt names and
# describe each with a schema.org JobPosting: Google builds its job search
# from exactly that. Only a site already identified as this employer's is
# tried, its careers subdomains first, and only within its robots rules.
OWN_SITE_HOSTS = 3

OWN_SITE_POSTINGS = 2

_CAREERS_SUBDOMAIN = r"(?:careers?|jobs|join|work|apply)"


def own_careers_hosts(host: str, pages: list[str]) -> list[str]:
    """The careers hosts an identified site's pages link on its own domain, then the site itself."""

    base = host.lower().removeprefix("www.")
    pattern = re.compile(
        rf"""https?://({_CAREERS_SUBDOMAIN}\.{re.escape(base)})(?=[/"'?#:]|$)""",
        re.IGNORECASE,
    )
    found = [match.lower() for page in pages for match in pattern.findall(page or "")]
    return list(dict.fromkeys([*found, host.lower()]))


def _text_client(fetch_text):
    """An httpx client whose every request is one page through the probe's own fetcher."""

    import httpx

    def answer(request):
        text = fetch_text(str(request.url))
        return httpx.Response(200, text=text) if text else httpx.Response(404, text="")

    return httpx.Client(transport=httpx.MockTransport(answer))


def find_own_site_board(
    company: str,
    hosts: list[str],
    *,
    fetch_text=_fetch_text,
    fetch_robots=_fetch_robots,
) -> tuple["BoardCandidate | None", str]:
    """An own careers site that lists this employer's postings, or None and why not, in plain words."""

    import httpx

    from backend.app.adapters.sitemap_jobs import _read_listing, parse_posting_page, site_for
    from backend.app.coverage.identity import same_employer

    reasons: list[str] = []
    for host in list(dict.fromkeys(hosts))[:OWN_SITE_HOSTS]:
        rules = fetch_robots(host)
        if not robots_allows(rules, f"https://{host}/sitemap.xml"):
            reasons.append(f"{host} does not allow ACE to read its sitemap")
            continue
        site = site_for(host)
        try:
            with _text_client(fetch_text) as http:
                listed, site = _read_listing(http, site, host)
        except (httpx.HTTPError, ValueError):
            listed = []
        if not listed:
            reasons.append(f"{host} lists no job pages in a sitemap")
            continue
        named: list[str] = []
        for entry in listed[:OWN_SITE_POSTINGS]:
            if not robots_allows(rules, entry.url):
                continue
            posting = parse_posting_page(fetch_text(entry.url + site.page_query) or "") or {}
            organization = posting.get("hiringOrganization")
            organization = organization[0] if isinstance(organization, list) and organization else organization
            name = organization.get("name") if isinstance(organization, dict) else organization
            if isinstance(name, str) and name.strip():
                named.append(" ".join(name.split()))
        if not named:
            reasons.append(f"{host}'s job pages carry no job data naming an employer")
            continue
        if not any(same_employer(company, name) for name in named):
            reasons.append(f"{host}'s job pages name {named[0]}, not {company}")
            continue
        evidence = f"Its own careers site {host} lists {len(listed)} job pages that name {named[0]}"
        return BoardCandidate(
            company=company,
            source_type="jobposting_sitemap",
            source_account=host,
            job_count=len(listed),
            evidence=evidence,
            source_host=host,
        ), ""
    return None, "; ".join(reasons)
