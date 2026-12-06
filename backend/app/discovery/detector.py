"""ATS detection for public ACE job-source discovery.

This module converts a public ATS-hosted job URL into a provider-neutral
source identity.

Detection does NOT verify that the source currently exists and does NOT
persist anything. Verification and persistence remain separate stages.

Examples:

    https://job-boards.greenhouse.io/acme/jobs/123
        -> GREENHOUSE / acme

    https://jobs.lever.co/acme/123
        -> LEVER / acme

    https://jobs.ashbyhq.com/Acme/123
        -> ASHBY / Acme

    https://jobs.smartrecruiters.com/Acme/123-title
        -> SMARTRECRUITERS / Acme
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import (
    unquote,
    urlparse,
)

from backend.app.scheduling.types import (
    SourceType,
)


@dataclass(
    frozen=True,
    slots=True,
)
class DetectedSourceIdentity:
    """ATS identity extracted from one public job or job-board URL."""

    source_type: SourceType
    source_account: str
    source_host: str

    def __post_init__(
        self,
    ) -> None:
        account = (
            self.source_account.strip()
        )

        host = (
            self.source_host
            .strip()
            .lower()
            .rstrip(".")
        )

        if not account:
            raise ValueError(
                "source_account must not be empty."
            )

        if not host:
            raise ValueError(
                "source_host must not be empty."
            )

        object.__setattr__(
            self,
            "source_account",
            account,
        )

        object.__setattr__(
            self,
            "source_host",
            host,
        )


def _prepare_url(
    value: str,
) -> str:
    """Normalize ordinary, scheme-less, and scheme-relative URLs."""

    normalized = value.strip()

    if not normalized:
        return ""

    if normalized.startswith("//"):
        return (
            "https:"
            + normalized
        )

    if "://" not in normalized:
        return (
            "https://"
            + normalized
        )

    return normalized


def _path_segments(
    path: str,
) -> tuple[
    str,
    ...,
]:
    """Return decoded, non-empty URL path segments."""

    result: list[
        str
    ] = []

    for raw_segment in (
        path.split("/")
    ):
        if not raw_segment:
            continue

        segment = (
            unquote(
                raw_segment
            )
            .strip()
        )

        if segment:
            result.append(
                segment
            )

    return tuple(
        result
    )


def _detect_greenhouse(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Greenhouse-hosted boards and individual postings."""

    is_greenhouse_host = (
        host.endswith(
            ".greenhouse.io"
        )
        and (
            host.startswith(
                "boards."
            )
            or host.startswith(
                "job-boards."
            )
        )
    )

    if (
        not is_greenhouse_host
        or not segments
    ):
        return None

    # Existing ACE Greenhouse identities are normalized lowercase.
    account = (
        segments[
            0
        ].lower()
    )

    return DetectedSourceIdentity(
        source_type=(
            SourceType.GREENHOUSE
        ),
        source_account=account,
        source_host=host,
    )


def _detect_lever(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Lever-hosted job sites.

    source_host is retained because Lever has multiple hosted regions,
    including the normal and EU job domains.
    """

    valid_hosts = {
        "jobs.lever.co",
        "jobs.eu.lever.co",
    }

    if (
        host not in valid_hosts
        or not segments
    ):
        return None

    return DetectedSourceIdentity(
        source_type=(
            SourceType.LEVER
        ),
        source_account=(
            segments[
                0
            ]
        ),
        source_host=host,
    )


def _detect_ashby(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Ashby-hosted job boards and postings."""

    if (
        host
        != "jobs.ashbyhq.com"
        or not segments
    ):
        return None

    # Do not lowercase this value.
    #
    # Ashby describes the first path component as the organization's
    # jobs-page name. Preserve the URL representation for later fetches.
    return DetectedSourceIdentity(
        source_type=(
            SourceType.ASHBY
        ),
        source_account=(
            segments[
                0
            ]
        ),
        source_host=host,
    )


def _smartrecruiters_account(
    segments: tuple[
        str,
        ...,
    ],
) -> str | None:
    """Extract a SmartRecruiters company identifier.

    Supported forms include:

        /CompanyName/123-job-title

    and:

        /oneclick-ui/company/CompanyName/publication/<uuid>
    """

    if not segments:
        return None

    if (
        len(
            segments
        )
        >= 3
        and segments[
            0
        ].casefold()
        == "oneclick-ui"
        and segments[
            1
        ].casefold()
        == "company"
    ):
        return segments[
            2
        ]

    return segments[
        0
    ]


def _detect_smartrecruiters(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect SmartRecruiters career and job URLs."""

    valid_hosts = {
        "jobs.smartrecruiters.com",
        "careers.smartrecruiters.com",
    }

    if host not in valid_hosts:
        return None

    account = (
        _smartrecruiters_account(
            segments
        )
    )

    if account is None:
        return None

    return DetectedSourceIdentity(
        source_type=(
            SourceType.SMARTRECRUITERS
        ),
        source_account=account,
        source_host=host,
    )


WORKDAY_HOST_PATTERN = re.compile(
    r"^(?P<tenant>[a-z0-9][a-z0-9-]*)"
    r"\.wd\d+"
    r"\.myworkdayjobs\.com$"
)


def _detect_workday(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Workday tenant URLs.

    Workday identity needs both the tenant and the career-site name:

        https://gdit.wd5.myworkdayjobs.com/external_career_site/job/...
                ^tenant                    ^site

    The site is the first path segment, except on localised boards where
    a locale precedes it (``/en-US/site/job/...``).
    """

    match = WORKDAY_HOST_PATTERN.match(
        host
    )

    if match is None:
        return None

    if not segments:
        return None

    site = segments[0]

    # Skip a leading locale such as en-US or fr-CA.
    if re.fullmatch(
        r"[a-z]{2}(?:-[A-Za-z]{2})?",
        site,
    ) and len(segments) > 1:
        site = segments[1]

    if not site or site.lower() == "job":
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.WORKDAY,
        source_account=(
            f"{match.group('tenant')}"
            f"/{site}"
        ),
        source_host=host,
    )


# Workday's second public address for the same boards:
#
#     https://wd5.myworkdaysite.com/recruiting/chewy/External/job/...
#                                              ^tenant ^site
#
# Chewy's postings link here, and none of them were recognised: the
# coverage probe found no board for Chewy, and a Chewy "Software
# Engineer I" posted the day before was never read. The same tenant
# answers on its usual host, which is the one recorded, so a board
# reached either way is one source.
WORKDAY_SITE_HOST_PATTERN = re.compile(
    r"^(?P<cluster>wd\d+)\.myworkdaysite\.com$"
)


def _detect_workday_site(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect myworkdaysite.com recruiting URLs."""

    match = WORKDAY_SITE_HOST_PATTERN.match(
        host
    )

    if match is None:
        return None

    parts = list(
        segments
    )

    # A leading locale: /en-US/recruiting/...
    if parts and re.fullmatch(
        r"[a-z]{2}(?:-[A-Za-z]{2})?",
        parts[0],
    ):
        parts = parts[1:]

    if (
        len(parts) < 3
        or parts[0].lower() != "recruiting"
    ):
        return None

    tenant = parts[1].lower()

    site = parts[2]

    if not re.fullmatch(
        r"[a-z0-9][a-z0-9-]*",
        tenant,
    ) or not site or site.lower() == "job":
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.WORKDAY,
        source_account=f"{tenant}/{site}",
        source_host=(
            f"{tenant}.{match.group('cluster')}"
            ".myworkdayjobs.com"
        ),
    )


# Oracle Recruiting Cloud candidate sites:
#
#     https://egug.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/
#         sites/CX_1/job/26013256
#
# The account is the host and the site number together.
ORACLE_HOST_PATTERN = re.compile(
    r"^[a-z0-9][a-z0-9.-]*\.oraclecloud\.com$"
)


def _detect_oracle_recruiting(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Oracle Recruiting Cloud candidate-experience URLs."""

    if ORACLE_HOST_PATTERN.match(
        host
    ) is None:
        return None

    lowered = [
        segment.lower()
        for segment in segments
    ]

    if (
        "candidateexperience" not in lowered
        or "sites" not in lowered
    ):
        return None

    index = lowered.index(
        "sites"
    )

    if index + 1 >= len(segments):
        return None

    site = segments[index + 1]

    if not re.fullmatch(
        r"[A-Za-z0-9_-]+",
        site,
    ):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.ORACLE_RECRUITING,
        source_account=f"{host}/{site}",
        source_host=host,
    )


def _detect_workable(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect apply.workable.com boards: /{account}/j/{shortcode}/."""

    if host != "apply.workable.com" or not segments:
        return None

    account = segments[0].lower()

    if account in {"api", "j", "careers"} or not re.fullmatch(
        r"[a-z0-9][a-z0-9-]*",
        account,
    ):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.WORKABLE,
        source_account=account,
        source_host=host,
    )


# Paths on jobs.gem.com that are Gem's own pages, not a board.
_GEM_RESERVED = frozenset(
    {
        "api",
        "job_board",
        "static",
        "assets",
        "embed",
    }
)


def _detect_gem(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Gem boards: jobs.gem.com/{board}/{posting}.

    ACE reads a Gem board from its public API, so the identity carries
    the API host, as boards registered by hand already do (Groq's,
    Retool's). Startup networks link hundreds of postings here --
    Luma AI's and Agora's among them -- and every one went unread
    because the detector did not know the host.
    """

    if host != "jobs.gem.com" or not segments:
        return None

    board = segments[0]

    if board.casefold() in _GEM_RESERVED or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]*",
        board,
    ):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.GEM,
        source_account=board,
        source_host="api.gem.com",
    )


def _detect_bamboohr(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect BambooHR boards: <account>.bamboohr.com/careers[/<id>] (or /jobs)."""

    if not host.endswith(".bamboohr.com"):
        return None

    account = host.removesuffix(".bamboohr.com")

    if "." in account or account in ("www", "api", "app") or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", account):
        return None

    if segments and segments[0] not in ("careers", "jobs"):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.BAMBOOHR,
        source_account=account,
        source_host=host,
    )


def _detect_icims(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect iCIMS careers sites: <site>.icims.com/jobs/... (the site's host names the board)."""

    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.icims\.com", host) or host.startswith(("www.", "api.", "cdn")):
        return None

    if not segments or segments[0] != "jobs":
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.ICIMS,
        source_account=host,
        source_host=host,
    )


def _detect_paylocity(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Paylocity boards: recruiting.paylocity.com/Recruiting/Jobs/All/<board id>.

    A posting link (/Recruiting/Jobs/Details/<id>) names no board, so only the
    board's own address is a board.
    """

    if host != "recruiting.paylocity.com" or len(segments) < 4:
        return None

    if [part.lower() for part in segments[:3]] != ["recruiting", "jobs", "all"]:
        return None

    board = segments[3].lower()

    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", board):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.PAYLOCITY,
        source_account=board,
        source_host=host,
    )


def _detect_clearcompany(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect ClearCompany boards: apply.clearcompany.com/<board>, <board>.clearcompany.com/careers/...
    (a posting's apply page) and the older <board>.hrmdirect.com, which forwards to the same board."""

    from backend.app.adapters.clearcompany import RESERVED

    board = None

    if host == "apply.clearcompany.com":
        board = segments[0].lower() if segments else None
    elif host.endswith(".hrmdirect.com"):
        board = host.removesuffix(".hrmdirect.com")
    elif host.endswith(".clearcompany.com") and segments and segments[0].lower() == "careers":
        board = host.removesuffix(".clearcompany.com")

    if (
        not board
        or "." in board
        or board in RESERVED
        or board in ("www", "apply", "app", "api", "careers-api", "careers-content", "cc-client-cdn")
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", board)
    ):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.CLEARCOMPANY,
        source_account=board,
        source_host="apply.clearcompany.com",
    )


def _detect_teamtailor(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Teamtailor career sites on <company>.teamtailor.com. A company's own domain cannot be told
    from its address alone, so only Teamtailor's hosts are detected."""

    from backend.app.adapters.teamtailor import RESERVED

    if not host.endswith(".teamtailor.com"):
        return None

    company = host.removesuffix(".teamtailor.com")

    if "." in company or company in RESERVED or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", company):
        return None

    if segments and segments[0].lower() not in ("jobs", "departments", "locations", "people", "connect"):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.TEAMTAILOR,
        source_account=host,
        source_host=host,
    )


def _detect_pinpoint(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Pinpoint career sites on <company>.pinpointhq.com (a company's own domain cannot be told apart)."""

    from backend.app.adapters.pinpoint import RESERVED

    if not host.endswith(".pinpointhq.com"):
        return None

    company = host.removesuffix(".pinpointhq.com")

    if "." in company or company in RESERVED or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", company):
        return None

    if segments and segments[0].lower() in ("mydata", "admin", "companies", "users"):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.PINPOINT,
        source_account=host,
        source_host=host,
    )


def _detect_jazzhr(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect JazzHR boards: <company>.applytojob.com/apply[/<id>/<title>]."""

    from backend.app.adapters.jazzhr import RESERVED

    if not host.endswith(".applytojob.com"):
        return None

    company = host.removesuffix(".applytojob.com")

    if "." in company or company in RESERVED or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", company):
        return None

    if segments and segments[0].lower() != "apply":
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.JAZZHR,
        source_account=company,
        source_host=host,
    )


def _detect_recruitee(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Recruitee career sites on <company>.recruitee.com (a company's own domain cannot be told apart)."""

    from backend.app.adapters.recruitee import RESERVED

    if not host.endswith(".recruitee.com"):
        return None

    company = host.removesuffix(".recruitee.com")

    if "." in company or company in RESERVED or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", company):
        return None

    if segments and segments[0].lower() not in ("o", "api", "l"):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.RECRUITEE,
        source_account=host,
        source_host=host,
    )


def _subdomain_board(host: str, domain: str, reserved, first_segments, segments) -> str | None:
    """The company label of <company>.<domain> when the path is the board's own, or None."""

    if not host.endswith("." + domain):
        return None
    company = host.removesuffix("." + domain)
    if "." in company or company in reserved or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", company):
        return None
    if segments and segments[0].lower() not in first_segments:
        return None
    return company


def _detect_applicantpro(*, host: str, segments: tuple[str, ...]) -> DetectedSourceIdentity | None:
    """isolved Talent Acquisition boards: <company>.applicantpro.com/jobs/ or <company>.isolvedhire.com/jobs/."""

    from backend.app.adapters.applicantpro import DOMAINS, RESERVED

    for domain in DOMAINS:
        company = _subdomain_board(host, domain, RESERVED, ("jobs",), segments)
        if company is not None:
            return DetectedSourceIdentity(source_type=SourceType.APPLICANTPRO, source_account=host, source_host=host)
    return None


def _detect_careerplug(*, host: str, segments: tuple[str, ...]) -> DetectedSourceIdentity | None:
    """CareerPlug boards: <company>.careerplug.com/jobs[/<id>]."""

    from backend.app.adapters.careerplug import RESERVED

    company = _subdomain_board(host, "careerplug.com", RESERVED, ("jobs",), segments)
    if company is None:
        return None
    return DetectedSourceIdentity(source_type=SourceType.CAREERPLUG, source_account=company, source_host=host)


def _detect_trakstar(*, host: str, segments: tuple[str, ...]) -> DetectedSourceIdentity | None:
    """Trakstar Hire boards: <company>.hire.trakstar.com[/jobs/<id>]."""

    from backend.app.adapters.trakstar import RESERVED

    company = _subdomain_board(host, "hire.trakstar.com", RESERVED, ("jobs", "jobfeeds"), segments)
    if company is None:
        return None
    return DetectedSourceIdentity(source_type=SourceType.TRAKSTAR, source_account=company, source_host=host)


def _detect_applicantstack(*, host: str, segments: tuple[str, ...]) -> DetectedSourceIdentity | None:
    """ApplicantStack boards: <company>.applicantstack.com/x/openings or /x/detail/<id>."""

    from backend.app.adapters.applicantstack import RESERVED

    company = _subdomain_board(host, "applicantstack.com", RESERVED, ("x",), segments)
    if company is None or (len(segments) > 1 and segments[1].lower() not in ("openings", "detail")):
        return None
    return DetectedSourceIdentity(source_type=SourceType.APPLICANTSTACK, source_account=company, source_host=host)


def _detect_freshteam(*, host: str, segments: tuple[str, ...]) -> DetectedSourceIdentity | None:
    """Freshteam career sites: <company>.freshteam.com/jobs[/<id>/<title>]."""

    from backend.app.adapters.freshteam import RESERVED

    company = _subdomain_board(host, "freshteam.com", RESERVED, ("jobs",), segments)
    if company is None:
        return None
    return DetectedSourceIdentity(source_type=SourceType.FRESHTEAM, source_account=company, source_host=host)


def _detect_trinethire(*, host: str, segments: tuple[str, ...]) -> DetectedSourceIdentity | None:
    """TriNet Hire boards: app.trinethire.com/companies/<id>-<name>[/jobs[/<id>-<title>]]."""

    from backend.app.adapters.trinethire import HOST, board_account

    if host != HOST or len(segments) < 2 or segments[0].lower() != "companies":
        return None
    try:
        account = board_account(segments[1])
    except ValueError:
        return None
    if len(segments) > 2 and segments[2].lower() != "jobs":
        return None
    return DetectedSourceIdentity(source_type=SourceType.TRINETHIRE, source_account=account, source_host=host)


def _detect_polymer(*, host: str, segments: tuple[str, ...]) -> DetectedSourceIdentity | None:
    """Polymer boards: jobs.polymer.co/<company>[/<id>]."""

    from backend.app.adapters.polymer import HOST, board_account

    if host != HOST or not segments or len(segments) > 2:
        return None
    try:
        account = board_account(segments[0])
    except ValueError:
        return None
    if len(segments) == 2 and not segments[1].isdigit():
        return None
    return DetectedSourceIdentity(source_type=SourceType.POLYMER, source_account=account, source_host=host)


def _detect_rippling(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect Rippling boards: ats.rippling.com/<board>/jobs[/<id>], or the board API."""

    if host == "ats.rippling.com" and len(segments) >= 1:
        board = segments[0].lower()
    elif host == "api.rippling.com" and segments[:5] == ("platform", "api", "ats", "v1", "board") and len(segments) >= 6:
        board = segments[5].lower()
    else:
        return None

    if board in ("internal", "api") or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", board):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.RIPPLING,
        source_account=board,
        source_host="ats.rippling.com",
    )


# Hosts whose "/job/<slug>/<id>/" paths are not SuccessFactors careers sites.
_NOT_SUCCESSFACTORS = (
    "linkedin.com",
    "indeed.com",
    "glassdoor.com",
    "ycombinator.com",
    "builtin.com",
    "wellfound.com",
)


def _detect_successfactors(
    *,
    host: str,
    segments: tuple[
        str,
        ...,
    ],
) -> DetectedSourceIdentity | None:
    """Detect SuccessFactors careers sites: https://<host>/job/<city>-<title>/<id>/.

    Only the path's shape names it, so the board is read before it is ever
    trusted: a site whose /sitemap.xml is not a SuccessFactors job feed fails
    that read and is never added.
    """

    if (
        len(segments) != 3
        or segments[0] != "job"
        or not re.fullmatch(r"\d{6,}", segments[2])
        or any(host == bad or host.endswith("." + bad) for bad in _NOT_SUCCESSFACTORS)
    ):
        return None

    return DetectedSourceIdentity(
        source_type=SourceType.SUCCESSFACTORS,
        source_account=host,
        source_host=host,
    )


def detect_source_from_url(
    url: str,
) -> DetectedSourceIdentity | None:
    """Detect the ATS/source identity represented by a public URL.

    Unknown hosts return None rather than raising because public discovery
    documents naturally contain many non-ATS links.
    """

    normalized_url = (
        _prepare_url(
            url
        )
    )

    if not normalized_url:
        return None

    try:
        parsed = urlparse(
            normalized_url
        )

        host = (
            parsed.hostname
            or ""
        ).lower().rstrip(".")

    except ValueError:
        return None

    if not host:
        return None

    segments = (
        _path_segments(
            parsed.path
        )
    )

    detectors = (
        _detect_greenhouse,
        _detect_lever,
        _detect_ashby,
        _detect_smartrecruiters,
        _detect_workday,
        _detect_workday_site,
        _detect_oracle_recruiting,
        _detect_workable,
        _detect_gem,
        _detect_bamboohr,
        _detect_rippling,
        _detect_icims,
        _detect_paylocity,
        _detect_clearcompany,
        _detect_teamtailor,
        _detect_pinpoint,
        _detect_jazzhr,
        _detect_recruitee,
        _detect_applicantpro,
        _detect_careerplug,
        _detect_trakstar,
        _detect_applicantstack,
        _detect_freshteam,
        _detect_trinethire,
        _detect_polymer,
        # Last: it reads only the path, so every named host is tried first.
        _detect_successfactors,
    )

    for detector in detectors:
        detected = detector(
            host=host,
            segments=segments,
        )

        if detected is not None:
            return detected

    return None