"""Domain types for ACE source scheduling.

These types describe which external job sources ACE should monitor and
provide the provider-neutral snapshot representation consumed by the
scheduler.

Provider-specific fetching remains owned by source adapters/runners.
"""

from dataclasses import dataclass
from datetime import (
    datetime,
    timezone,
)
from enum import StrEnum

from backend.app.models.job import (
    CanonicalJob,
)


DEFAULT_POLL_INTERVAL_SECONDS = 300


# Workday caps a page at twenty postings, so a large tenant costs about
# a hundred list requests before any description is read. A thirty
# minute cadence keeps a scheduler cycle sane; enterprise employers do
# not post often enough to need more.
WORKDAY_POLL_INTERVAL_SECONDS = 1800


class SourceType(StrEnum):
    """External job-source families supported by ACE."""

    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    SMARTRECRUITERS = "smartrecruiters"
    WORKDAY = "workday"
    AMAZON = "amazon"
    SIMPLIFY = "simplify"
    # Zapply's public new grad software list (DIS-12): read as pointers
    # to employer postings, like Simplify's, never as coverage.
    ZAPPLY = "zapply"
    # Workable's public job file (DIS-05): every posting on Workable's own
    # job board in one file, read as pointers like Simplify's, never as
    # coverage, and never closing a posting read from an employer's board.
    WORKABLE_FEED = "workable_feed"
    # FreeHire's Workday postings, read as copies while ACE cannot read
    # Workday itself or has not registered the board (owner, 2026-12-07).
    FREEHIRE = "freehire"
    # NLx's newest software postings, read as copies linked through NLx's
    # job page until ACE finds the employer's own (owner, 2026-12-12).
    NLX = "nlx"
    # SAP SuccessFactors careers sites (DIS-08): one job feed per company,
    # named by the site's host.
    SUCCESSFACTORS = "successfactors"
    # BambooHR and Rippling boards (DIS-09): a list, then each posting.
    BAMBOOHR = "bamboohr"
    RIPPLING = "rippling"
    # iCIMS careers sites (DIS-09): read through their sitemap and each
    # posting's JobPosting, by the site's host.
    ICIMS = "icims"
    # Paylocity boards (DIS-09): a list on the board page, then each posting.
    PAYLOCITY = "paylocity"
    # ClearCompany boards (DIS-09, Chat 9): the board page names its career
    # site, whose public list carries every posting with its description.
    CLEARCOMPANY = "clearcompany"
    # Teamtailor career sites (DIS-09, Chat 9): one public feed a site.
    TEAMTAILOR = "teamtailor"
    # Pinpoint career sites (DIS-09, Chat 9): one public postings list a site.
    PINPOINT = "pinpoint"
    # JazzHR boards (DIS-09, Chat 9): the board page's list, then each posting.
    JAZZHR = "jazzhr"
    # Recruitee career sites (DIS-09, Chat 9): its documented public offers API.
    RECRUITEE = "recruitee"
    # Readers added in Chat 10 (DIS-09 part 3, owner approved 2026-12-06).
    # isolved Talent Acquisition boards on applicantpro.com and isolvedhire.com.
    APPLICANTPRO = "applicantpro"
    CAREERPLUG = "careerplug"
    # Trakstar Hire boards: one RSS feed a board.
    TRAKSTAR = "trakstar"
    APPLICANTSTACK = "applicantstack"
    FRESHTEAM = "freshteam"
    TRINETHIRE = "trinethire"
    POLYMER = "polymer"
    EIGHTFOLD = "eightfold"
    # Eightfold's newer product line, found on Amdocs. Kept as a
    # distinct source type rather than a branch inside EIGHTFOLD
    # because the response shapes genuinely differ: different routes,
    # different field names, no shared parsing to fork on.
    EIGHTFOLD_PCSX = "eightfold_pcsx"
    # A university-recruiting platform, not one company's own board.
    # Employers post early-career roles to it *instead of* their own
    # ATS, so these postings exist nowhere an employer-board adapter
    # can reach. Kept as its own type because the apply link is
    # RippleMatch's rather than the employer's, which is a weaker link
    # than every other source and should stay visible as one.
    RIPPLEMATCH = "ripplematch"
    AVATURE = "avature"
    # ByteDance's own careers API, behind both jobs.bytedance.com and
    # lifeattiktok.com. The account names the portal: "bytedance" or
    # "tiktok".
    BYTEDANCE = "bytedance"
    # Oracle's HCM cloud. The account is "{host}/{siteNumber}".
    ORACLE_RECRUITING = "oracle_recruiting"
    # apply.workable.com boards. The account is the board's slug.
    WORKABLE = "workable"
    # IBM's own careers search, read because careers.ibm.com sits behind
    # a bot challenge. One account: "careers.ibm.com".
    IBM = "ibm"
    # The job list Atlassian's own careers site loads. One account:
    # "atlassian".
    ATLASSIAN = "atlassian"
    # Apple's own careers search, its software and machine-learning
    # teams in the US. One account: "jobs.apple.com".
    APPLE = "apple"
    # The openings Shopify's own careers page carries. One account:
    # "www.shopify.com".
    SHOPIFY = "shopify"
    # iCIMS Jibe careers sites' job API. The account is where the job
    # pages live: "careers.sig.com", "careers.amd.com/careers-home".
    JIBE = "jibe"
    # jobs.gem.com boards, through Gem's public job board API. The
    # account is the board's name.
    GEM = "gem"
    # The first page of Google's own careers searches, newest first:
    # robots.txt allows no other. One account: "google.com".
    GOOGLE = "google"
    # A careers site's sitemap of every posting, each posting's page
    # read for its JSON-LD JobPosting: Meta, and the Radancy sites of
    # Intuit, Arm and Synopsys. The account is the site's host.
    JOBPOSTING_SITEMAP = "jobposting_sitemap"


def _require_non_empty(
    value: str,
    *,
    field_name: str,
) -> str:
    """Normalize and validate a required textual configuration value."""

    normalized = value.strip()

    if not normalized:
        raise ValueError(
            f"{field_name} must not be empty."
        )

    return normalized


def _require_positive_integer(
    value: int,
    *,
    field_name: str,
) -> int:
    """Validate a strictly positive integer configuration value."""

    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value <= 0
    ):
        raise ValueError(
            f"{field_name} must be a positive integer."
        )

    return value


def _require_aware_datetime(
    value: datetime,
    *,
    field_name: str,
) -> datetime:
    """Require an aware timestamp and normalize it to UTC."""

    if (
        value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(
            (
                f"{field_name} must be "
                "timezone-aware."
            )
        )

    return value.astimezone(
        timezone.utc
    )


@dataclass(frozen=True, slots=True)
class SourceDefinition:
    """Configuration for one independently pollable ACE job source.

    `source_type` identifies the ATS/provider family.

    `source_account` is the provider-specific durable account identity.
    For Greenhouse this is the board token.

    The pair:

        source_type + source_account

    must be globally unique within an ACE source registry.
    """

    source_type: SourceType

    source_account: str

    company_name: str

    source_host: str | None = None

    enabled: bool = True

    poll_interval_seconds: int = (
        DEFAULT_POLL_INTERVAL_SECONDS
    )

    def __post_init__(self) -> None:
        """Normalize and validate immutable source configuration."""

        normalized_source_account = (
            _require_non_empty(
                self.source_account,
                field_name="source_account",
            )
        )

        normalized_company_name = (
            _require_non_empty(
                self.company_name,
                field_name="company_name",
            )
        )

        normalized_source_host: str | None = None

        if self.source_host is not None:
            normalized_source_host = (
                self.source_host
                .strip()
                .lower()
                .rstrip(".")
            )

            if not normalized_source_host:
                raise ValueError(
                    "source_host must not be empty."
                )

        normalized_poll_interval = (
            _require_positive_integer(
                self.poll_interval_seconds,
                field_name=(
                    "poll_interval_seconds"
                ),
            )
        )

        object.__setattr__(
            self,
            "source_account",
            normalized_source_account,
        )

        object.__setattr__(
            self,
            "company_name",
            normalized_company_name,
        )

        object.__setattr__(
            self,
            "source_host",
            normalized_source_host,
        )

        object.__setattr__(
            self,
            "poll_interval_seconds",
            normalized_poll_interval,
        )

    @property
    def identity(
        self,
    ) -> tuple[
        SourceType,
        str,
    ]:
        """Return the durable registry identity for this source."""

        return (
            self.source_type,
            self.source_account,
        )


@dataclass(frozen=True, slots=True)
class FetchedSourceSnapshot:
    """Provider-neutral result of fetching one configured job source.

    The scheduler should not need to know whether jobs came from
    Greenhouse, Lever, Ashby, or another provider.

    Provider-specific runners normalize their output into this type.
    """

    source_definition: SourceDefinition

    detected_at: datetime

    jobs: tuple[
        CanonicalJob,
        ...,
    ]

    # True when the provider answered "not modified", so the job list is
    # byte-identical to the previous poll. Nothing was added, edited or
    # closed, so the whole diff can be skipped.
    unchanged: bool = False

    # HTTP validators to send on the next poll of this source.
    etag: str | None = None

    last_modified: str | None = None

    # False when the provider could not be read in full -- a Workday
    # tenant whose search stops at 2,000 postings and cannot be split
    # below that. What was read is stored and evaluated, but nothing is
    # closed: a posting missing from part of a board says nothing about
    # whether it is still open.
    complete: bool = True

    def __post_init__(self) -> None:
        """Validate cross-provider snapshot invariants."""

        normalized_detected_at = (
            _require_aware_datetime(
                self.detected_at,
                field_name="detected_at",
            )
        )

        for job in self.jobs:
            if (
                job.source
                != self.source_definition
                .source_type.value
            ):
                raise ValueError(
                    (
                        "Fetched job source does not "
                        "match source definition: "
                        f"{job.source!r} != "
                        f"{self.source_definition.source_type.value!r}."
                    )
                )

        object.__setattr__(
            self,
            "detected_at",
            normalized_detected_at,
        )

    @property
    def source_type(
        self,
    ) -> SourceType:
        """Return the configured provider family."""

        return (
            self.source_definition
            .source_type
        )

    @property
    def source(
        self,
    ) -> str:
        """Return the canonical source identifier used by persistence."""

        return self.source_type.value

    @property
    def source_account(
        self,
    ) -> str:
        """Return the durable provider account identity."""

        return (
            self.source_definition
            .source_account
        )

    @property
    def company_name(
        self,
    ) -> str:
        """Return the human-readable company name."""

        return (
            self.source_definition
            .company_name
        )

    @property
    def job_count(
        self,
    ) -> int:
        """Return the number of jobs observed in this snapshot."""

        return len(
            self.jobs
        )