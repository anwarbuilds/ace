"""Provider dispatch for ACE scheduled source fetching.

This layer converts provider-specific source execution into a common
FetchedSourceSnapshot.

It intentionally performs no database, evaluation, outbox, or email
work. Those responsibilities belong to later orchestration layers.
"""

from collections.abc import (
    Callable,
    Mapping,
    Sequence,
)
from datetime import datetime, timedelta, timezone
import logging
from typing import Protocol

from backend.app.adapters.ashby import (
    fetch_ashby_jobs,
)
from backend.app.adapters.greenhouse import (
    fetch_greenhouse_jobs,
)
from backend.app.adapters.lever import (
    fetch_lever_jobs,
)
from backend.app.adapters.smartrecruiters import (
    fetch_smartrecruiters_jobs,
)
from backend.app.adapters.eightfold import (
    fetch_eightfold_jobs,
)
from backend.app.adapters.eightfold_pcsx import (
    fetch_eightfold_pcsx_jobs,
)
from backend.app.coverage.benchmark import (
    company_keys,
)
from backend.app.adapters.amazon import (
    fetch_amazon_jobs,
)
from backend.app.adapters.avature import (
    fetch_avature_jobs,
)
from backend.app.adapters.bytedance import (
    fetch_bytedance_jobs,
)
from backend.app.adapters.oracle_recruiting import (
    fetch_oracle_recruiting_jobs,
)
from backend.app.adapters.workable import (
    fetch_workable_jobs,
)
from backend.app.adapters.ibm import (
    fetch_ibm_jobs,
)
from backend.app.adapters.atlassian import (
    fetch_atlassian_jobs,
)
from backend.app.adapters.apple import (
    fetch_apple_jobs,
)
from backend.app.adapters.shopify import (
    fetch_shopify_jobs,
)
from backend.app.adapters.jibe import (
    fetch_jibe_jobs,
)
from backend.app.adapters.gem import (
    fetch_gem_jobs,
)
from backend.app.adapters.successfactors import (
    fetch_successfactors_jobs,
)
from backend.app.adapters.bamboohr import (
    fetch_bamboohr_jobs,
)
from backend.app.adapters.rippling import (
    fetch_rippling_jobs,
)
from backend.app.adapters.paylocity import (
    fetch_paylocity_jobs,
)
from backend.app.adapters.clearcompany import (
    fetch_clearcompany_jobs,
)
from backend.app.adapters.teamtailor import (
    fetch_teamtailor_jobs,
)
from backend.app.adapters.pinpoint import (
    fetch_pinpoint_jobs,
)
from backend.app.adapters.jazzhr import (
    fetch_jazzhr_jobs,
)
from backend.app.adapters.recruitee import (
    fetch_recruitee_jobs,
)
from backend.app.adapters.applicantpro import fetch_applicantpro_jobs
from backend.app.adapters.applicantstack import fetch_applicantstack_jobs
from backend.app.adapters.careerplug import fetch_careerplug_jobs
from backend.app.adapters.freshteam import fetch_freshteam_jobs
from backend.app.adapters.polymer import fetch_polymer_jobs
from backend.app.adapters.trakstar import fetch_trakstar_jobs
from backend.app.adapters.trinethire import fetch_trinethire_jobs
from backend.app.adapters.google import (
    fetch_google_jobs,
)
from backend.app.adapters.sitemap_jobs import (
    fetch_sitemap_jobs,
)
from backend.app.verification.employer_page import (
    EmployerPageVerifier,
)
from backend.app.adapters.ripplematch import (
    fetch_ripplematch_jobs,
)
from backend.app.adapters.zapply import (
    ZapplyRow,
    fetch_zapply_jobs,
    is_zapply_link,
    posting_id,
    workday_posting,
    workday_requisitions,
)
from backend.app.adapters.simplify import (
    fetch_simplify_jobs,
)
from backend.app.adapters.freehire_copies import (
    SOURCE as FREEHIRE_SOURCE,
    fetch_freehire_copies,
)
from backend.app.adapters.nlx_copies import (
    SOURCE as NLX_SOURCE,
    company_keys as nlx_company_keys,
    fetch_nlx_copies,
)
from backend.app.adapters.workable_feed import (
    SOURCE as WORKABLE_FEED_SOURCE,
    fetch_workable_feed_jobs,
    posting_code as workable_posting_code,
)
from backend.app.adapters.workday import (
    fetch_workday_jobs,
)
from backend.app.adapters.http_cache import (
    CacheValidators,
)
from backend.app.models.job import (
    CanonicalJob,
)
from backend.app.runners.prefilter import (
    build_detail_predicate,
)
from backend.app.runners.clock import (
    Clock,
    utc_now,
)
from backend.app.scheduling.types import (
    FetchedSourceSnapshot,
    SourceDefinition,
    SourceType,
)


ValidatorLookup = Callable[
    [
        "SourceDefinition",
    ],
    CacheValidators,
]


class SourceFetchHandler(Protocol):
    """Callable capable of fetching one configured source."""

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch and normalize one source snapshot."""


class ConditionalFetchResult(Protocol):
    """What a conditional adapter returns.

    Three values rather than one: the jobs, whether the provider said
    nothing had changed, and the validators to replay next poll.
    """


class GreenhouseFetcher(Protocol):
    """Callable capable of fetching one Greenhouse board."""

    def __call__(
        self,
        board_token: str,
        company_name: str,
        *,
        validators: CacheValidators | None = None,
    ) -> tuple[
        list[CanonicalJob],
        bool,
        CacheValidators,
    ]:
        """Fetch and normalize one Greenhouse board."""


class AshbyFetcher(Protocol):
    """Callable capable of fetching one Ashby source."""

    def __call__(
        self,
        board_name: str,
        company_name: str,
        *,
        validators: CacheValidators | None = None,
    ) -> tuple[
        list[CanonicalJob],
        bool,
        CacheValidators,
    ]:
        """Fetch and normalize one Ashby board."""


class SmartRecruitersFetcher(Protocol):
    """Callable capable of fetching one SmartRecruiters source."""

    def __call__(
        self,
        company_identifier: str,
        company_name: str,
        should_fetch_detail=None,
        *,
        validators: CacheValidators | None = None,
    ) -> tuple[
        list[CanonicalJob],
        bool,
        CacheValidators,
    ]:
        """Fetch and normalize one SmartRecruiters company."""


class LeverFetcher(Protocol):
    """Callable capable of fetching one Lever source."""

    def __call__(
        self,
        *,
        source_account: str,
        company_name: str,
        source_host: str | None,
        validators: CacheValidators | None = None,
    ) -> tuple[
        list[CanonicalJob],
        bool,
        CacheValidators,
    ]:
        """Fetch and normalize one Lever board."""


class WorkdayFetcher(Protocol):
    """Callable capable of fetching one Workday tenant."""

    def __call__(
        self,
        *,
        source_account: str,
        company_name: str,
        source_host: str | None,
        should_fetch_detail,
        known_posted: Mapping[str, datetime] | None = None,
    ) -> list[CanonicalJob]:
        """Fetch and normalize one Workday tenant."""


class AmazonFetcher(Protocol):
    """Callable capable of fetching Amazon postings."""

    def __call__(
        self,
        *,
        company_name: str,
    ) -> list[CanonicalJob]:
        """Fetch and normalize recent Amazon postings."""


class EightfoldFetcher(Protocol):
    """Callable capable of fetching one Eightfold career site."""

    def __call__(
        self,
        tenant_host: str,
        company_name: str,
        *,
        domain: str | None = None,
        should_fetch_detail=None,
    ) -> list[CanonicalJob]:
        """Fetch and normalize one Eightfold tenant."""


class EightfoldPcsxFetcher(Protocol):
    """Callable capable of fetching one Eightfold PCSX career site."""

    def __call__(
        self,
        tenant_host: str,
        company_name: str,
        *,
        domain: str | None = None,
        should_fetch_detail=None,
    ) -> list[CanonicalJob]:
        """Fetch and normalize one Eightfold PCSX tenant."""


class SimplifyFetcher(Protocol):
    """Callable capable of fetching one curated listing feed."""

    def __call__(
        self,
        *,
        source_account: str,
        company_name: str,
        validators: CacheValidators | None = None,
    ) -> tuple[
        list[CanonicalJob],
        bool,
        CacheValidators,
    ]:
        """Fetch a feed, reporting whether it changed."""


class UnsupportedSourceTypeError(
    LookupError
):
    """Raised when no fetch handler exists for a source type."""


class GreenhouseSourceFetcher:
    """Dispatch adapter for Greenhouse-backed source definitions."""

    def __init__(
        self,
        *,
        fetcher: GreenhouseFetcher = (
            fetch_greenhouse_jobs
        ),
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = (
            validator_lookup
        )

    def _validators(
        self,
        source: SourceDefinition,
    ):
        """Return the validators remembered for this source."""

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        if self._validator_lookup is None:
            return CacheValidators()

        return self._validator_lookup(
            source
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one Greenhouse source through the existing runner."""

        if (
            source.source_type
            != SourceType.GREENHOUSE
        ):
            raise ValueError(
                (
                    "GreenhouseSourceFetcher "
                    "requires a GREENHOUSE "
                    "SourceDefinition."
                )
            )

        jobs, unchanged, validators = (
            self._fetcher(
                source.source_account,
                source.company_name,
                validators=self._validators(
                    source
                ),
            )
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=(
                validators.last_modified
            ),
        )


class AshbySourceFetcher:
    """Dispatch adapter for Ashby-backed source definitions."""

    def __init__(
        self,
        *,
        fetcher: AshbyFetcher = (
            fetch_ashby_jobs
        ),
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = (
            validator_lookup
        )

    def _validators(
        self,
        source: SourceDefinition,
    ):
        """Return the validators remembered for this source."""

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        if self._validator_lookup is None:
            return CacheValidators()

        return self._validator_lookup(
            source
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one configured Ashby source."""

        if (
            source.source_type
            != SourceType.ASHBY
        ):
            raise ValueError(
                (
                    "AshbySourceFetcher "
                    "requires an ASHBY "
                    "SourceDefinition."
                )
            )

        jobs, unchanged, validators = (
            self._fetcher(
                source.source_account,
                source.company_name,
                validators=self._validators(
                    source
                ),
            )
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=(
                validators.last_modified
            ),
        )


class SmartRecruitersSourceFetcher:
    """Dispatch adapter for SmartRecruiters-backed sources."""

    def __init__(
        self,
        *,
        fetcher: SmartRecruitersFetcher = (
            fetch_smartrecruiters_jobs
        ),
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = (
            validator_lookup
        )

    def _validators(
        self,
        source: SourceDefinition,
    ):
        """Return the validators remembered for this source."""

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        if self._validator_lookup is None:
            return CacheValidators()

        return self._validator_lookup(
            source
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one configured SmartRecruiters source."""

        if (
            source.source_type
            != SourceType.SMARTRECRUITERS
        ):
            raise ValueError(
                (
                    "SmartRecruitersSourceFetcher "
                    "requires a SMARTRECRUITERS "
                    "SourceDefinition."
                )
            )

        jobs, unchanged, validators = (
            self._fetcher(
                source.source_account,
                source.company_name,
                should_fetch_detail=(
                    build_detail_predicate(
                        source=(
                            "smartrecruiters"
                        ),
                        company_name=(
                            source.company_name
                        ),
                    )
                ),
                validators=self._validators(
                    source
                ),
            )
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=(
                validators.last_modified
            ),
        )


class LeverSourceFetcher:
    """Dispatch adapter for Lever-backed source definitions."""

    def __init__(
        self,
        *,
        fetcher: LeverFetcher = (
            fetch_lever_jobs
        ),
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = (
            validator_lookup
        )

    def _validators(
        self,
        source: SourceDefinition,
    ):
        """Return the validators remembered for this source."""

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        if self._validator_lookup is None:
            return CacheValidators()

        return self._validator_lookup(
            source
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one Lever source using its configured region host."""

        if (
            source.source_type
            != SourceType.LEVER
        ):
            raise ValueError(
                (
                    "LeverSourceFetcher "
                    "requires a LEVER "
                    "SourceDefinition."
                )
            )

        jobs, unchanged, validators = (
            self._fetcher(
                source_account=(
                    source.source_account
                ),
                company_name=(
                    source.company_name
                ),
                source_host=(
                    source.source_host
                ),
                validators=self._validators(
                    source
                ),
            )
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=(
                self._clock()
            ),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=(
                validators.last_modified
            ),
        )


# Each Workday board is read in full this often; quick reads in between.
WORKDAY_FULL_READ_EVERY = timedelta(hours=24)

# After a stop Workday answers only a few requests before its next bot check
# (0 to 7 a day, 2026-12-06 to 12-11), and a full read by the job API spends
# several on one board. Until Workday has answered this long after a stop,
# each board is read by its sitemap, one request, and its full read waits.
WORKDAY_FULL_AFTER_STOP = timedelta(hours=1)

# One steady speed limit for every Workday request (adapters/workday.WorkdayPace).
from backend.app.adapters.workday import PACE as WORKDAY_PACE  # noqa: E402
from backend.app.adapters.workday import PAGE_PACE as WORKDAY_PAGE_PACE  # noqa: E402
from backend.app.adapters.workday import API_REST as WORKDAY_API_REST  # noqa: E402
from backend.app.scheduling.holds import PlatformHold  # noqa: E402
from backend.app.scheduling.holds import HOLDS  # noqa: E402


class WorkdaySourceFetcher:
    """Dispatch adapter for Workday-backed source definitions.

    ``posted_lookup`` gives the posted day ACE already holds for each of
    a tenant's postings, so a list label that still agrees with it does
    not count as an edit (``steady_posted_on`` in the adapter).
    """

    def __init__(
        self,
        *,
        fetcher: WorkdayFetcher = (
            fetch_workday_jobs
        ),
        clock: Clock = utc_now,
        posted_lookup: (
            Callable[
                [SourceDefinition],
                Mapping[str, datetime],
            ]
            | None
        ) = None,
        detail_lookup: (
            Callable[
                [SourceDefinition],
                Mapping[str, object],
            ]
            | None
        ) = None,
        hold: PlatformHold | None = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._posted_lookup = posted_lookup
        self._detail_lookup = detail_lookup
        # Workday's pause, so a sweep's read of a Workday board waits for
        # it like the scheduler's own turns (scheduling/holds.py).
        self._hold = hold
        # When each board was last read in full. Between full reads a board
        # reads only its newest pages (adapters/workday.QUICK_READ_PAGES),
        # which closes nothing; a full read once a day closes what left.
        # A board first seen since a restart starts on quick reads.
        self._last_full: dict[tuple[object, str], datetime] = {}

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one Workday tenant.

        The detail predicate is supplied here rather than inside the
        adapter, keeping provider code free of eligibility knowledge.
        """

        if (
            source.source_type
            != SourceType.WORKDAY
        ):
            raise ValueError(
                (
                    "WorkdaySourceFetcher "
                    "requires a WORKDAY "
                    "SourceDefinition."
                )
            )

        if self._hold is not None:
            self._hold.check(
                "workday"
            )

        known = (
            {}
            if self._posted_lookup is None
            else {
                "known_posted": (
                    self._posted_lookup(
                        source
                    )
                ),
            }
        )

        if self._detail_lookup is not None:
            moment = self._clock()
            last_full = self._last_full.setdefault(
                source.identity,
                moment,
            )
            full = moment - last_full >= WORKDAY_FULL_READ_EVERY
            if (
                full
                and self._hold is not None
                and self._hold.free_for() < WORKDAY_FULL_AFTER_STOP.total_seconds()
            ):
                full = False
            if full:
                self._last_full[source.identity] = moment
            known["quick"] = not full
            known["pace"] = WORKDAY_PACE
            # Quick reads by the career site's sitemap; full reads by the
            # job API unless it is resting (adapters/workday.ApiRest).
            known["crawl"] = True
            known["page_pace"] = WORKDAY_PAGE_PACE
            known["api_rest"] = WORKDAY_API_REST

        # A bot check holds every Workday read for a day (adapters/workday.py),
        # whatever kind of read this is.
        known["bot_check_hold"] = self._hold

        # What each posting's detail gave before, so it is not fetched
        # again on every read (adapters/workday.DETAIL_REFRESH_HOURS).
        if self._detail_lookup is not None:
            known["known_details"] = (
                self._detail_lookup(
                    source
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
            source_host=(
                source.source_host
            ),
            should_fetch_detail=(
                build_detail_predicate(
                    source="workday",
                    company_name=(
                        source.company_name
                    ),
                )
            ),
            **known,
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            # A tenant too large for Workday's search to return whole,
            # and with no facet to split it by, is read in part.
            complete=getattr(
                jobs,
                "complete",
                True,
            ),
        )


class AmazonSourceFetcher:
    """Dispatch adapter for Amazon's public search endpoint.

    Amazon is a search index rather than an employer board, so the
    source_account carries no provider identity; it exists only to give
    the catalog a stable key.
    """

    def __init__(
        self,
        *,
        fetcher: AmazonFetcher = (
            fetch_amazon_jobs
        ),
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch recent Amazon postings."""

        if (
            source.source_type
            != SourceType.AMAZON
        ):
            raise ValueError(
                (
                    "AmazonSourceFetcher "
                    "requires an AMAZON "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            company_name=(
                source.company_name
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class RippleMatchSourceFetcher:
    """Dispatch adapter for RippleMatch's public postings.

    Like the curated feed, this source spans many employers rather than
    one tenant, so ``source_account`` exists only to give the catalog a
    stable key and ``company_name`` is ignored -- each posting carries
    its own employer.

    Unconditional: the sitemap is served ``cache-control: no-cache``
    with no validator to replay, so there is nothing to send back and
    claiming otherwise would add a contract the source does not honour.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_ripplematch_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch every public RippleMatch posting."""

        if (
            source.source_type
            != SourceType.RIPPLEMATCH
        ):
            raise ValueError(
                (
                    "RippleMatchSourceFetcher "
                    "requires a RIPPLEMATCH "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class ByteDanceSourceFetcher:
    """Dispatch adapter for ByteDance's and TikTok's own careers sites.

    ``source_account`` names the portal -- "bytedance" or "tiktok" --
    and the adapter knows each portal's API host and posting URL.
    Unconditional: the API is a POST search with no validators.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_bytedance_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch every posting on one portal."""

        if (
            source.source_type
            != SourceType.BYTEDANCE
        ):
            raise ValueError(
                (
                    "ByteDanceSourceFetcher "
                    "requires a BYTEDANCE "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class OracleRecruitingSourceFetcher:
    """Dispatch adapter for Oracle Recruiting Cloud career sites.

    ``source_account`` is ``{host}/{siteNumber}``. Descriptions are
    fetched only for titles the gate could pass, and kept between polls
    in the shared reading store.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_oracle_recruiting_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch every posting on one career site."""

        if (
            source.source_type
            != SourceType.ORACLE_RECRUITING
        ):
            raise ValueError(
                (
                    "OracleRecruitingSourceFetcher "
                    "requires an ORACLE_RECRUITING "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
            should_fetch_detail=(
                build_detail_predicate(
                    source="oracle_recruiting",
                    company_name=(
                        source.company_name
                    ),
                )
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class WorkableSourceFetcher:
    """Dispatch adapter for apply.workable.com boards.

    ``source_account`` is the board's slug. Descriptions are fetched
    only for titles the gate could pass, and kept between polls in the
    shared reading store.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_workable_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch every posting on one board."""

        if (
            source.source_type
            != SourceType.WORKABLE
        ):
            raise ValueError(
                (
                    "WorkableSourceFetcher "
                    "requires a WORKABLE "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
            should_fetch_detail=(
                build_detail_predicate(
                    source="workable",
                    company_name=(
                        source.company_name
                    ),
                )
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class AtlassianSourceFetcher:
    """Dispatch adapter for the job list Atlassian's careers site loads.

    One request for the whole board, made conditional with the validators
    remembered from the last poll, so an unchanged list costs nothing.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_atlassian_jobs,
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = (
            validator_lookup
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch Atlassian's openings."""

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        if (
            source.source_type
            != SourceType.ATLASSIAN
        ):
            raise ValueError(
                (
                    "AtlassianSourceFetcher "
                    "requires an ATLASSIAN "
                    "SourceDefinition."
                )
            )

        jobs, unchanged, validators = self._fetcher(
            validators=(
                self._validator_lookup(source)
                if self._validator_lookup is not None
                else CacheValidators()
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=(
                validators.last_modified
            ),
        )


class IbmSourceFetcher:
    """Dispatch adapter for IBM's careers search.

    Read newest first, in full every two hours and otherwise only as far
    as the last few days; a partial read is reported as one, so it
    closes nothing.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_ibm_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch IBM's openings."""

        if (
            source.source_type
            != SourceType.IBM
        ):
            raise ValueError(
                (
                    "IbmSourceFetcher "
                    "requires an IBM "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            complete=getattr(
                jobs,
                "complete",
                True,
            ),
        )


class AppleSourceFetcher:
    """Dispatch adapter for Apple's careers search.

    Read newest first, in full every four hours and otherwise only as
    far as the last two days; a partial read is reported as one, so it
    closes nothing. A posting's own page is read once: what ACE already
    holds for it is handed back to the reader.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_apple_jobs,
        known_lookup: (
            Callable[
                [SourceDefinition],
                dict[str, tuple[str, str]],
            ]
            | None
        ) = None,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._known_lookup = known_lookup
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch Apple's openings."""

        if (
            source.source_type
            != SourceType.APPLE
        ):
            raise ValueError(
                (
                    "AppleSourceFetcher "
                    "requires an APPLE "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            should_fetch_detail=(
                build_detail_predicate(
                    source="apple",
                    company_name=(
                        source.company_name
                    ),
                )
            ),
            known=(
                self._known_lookup(source)
                if self._known_lookup is not None
                else None
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            complete=getattr(
                jobs,
                "complete",
                True,
            ),
        )


class ShopifySourceFetcher:
    """Dispatch adapter for Shopify's careers page.

    One page carries every posting, so every read is complete. A
    posting's own page is read once: what ACE already holds for it is
    handed back to the reader.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_shopify_jobs,
        known_lookup: (
            Callable[
                [SourceDefinition],
                dict[str, tuple[str, str]],
            ]
            | None
        ) = None,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._known_lookup = known_lookup
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch Shopify's openings."""

        if (
            source.source_type
            != SourceType.SHOPIFY
        ):
            raise ValueError(
                (
                    "ShopifySourceFetcher "
                    "requires a SHOPIFY "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            should_fetch_detail=(
                build_detail_predicate(
                    source="shopify",
                    company_name=(
                        source.company_name
                    ),
                )
            ),
            known=(
                self._known_lookup(source)
                if self._known_lookup is not None
                else None
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class JibeSourceFetcher:
    """Dispatch adapter for iCIMS Jibe careers sites.

    Read newest first, in full every four hours and otherwise only as
    far as the last few days; a partial read is reported as one, so it
    closes nothing.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_jibe_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one Jibe site's openings."""

        if (
            source.source_type
            != SourceType.JIBE
        ):
            raise ValueError(
                (
                    "JibeSourceFetcher "
                    "requires a JIBE "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            complete=getattr(
                jobs,
                "complete",
                True,
            ),
        )


class GoogleSourceFetcher:
    """Dispatch adapter for Google's careers searches.

    Only the first page of each search may be read, so every read is
    partial and closes nothing.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_google_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch the newest of Google's openings."""

        if (
            source.source_type
            != SourceType.GOOGLE
        ):
            raise ValueError(
                (
                    "GoogleSourceFetcher "
                    "requires a GOOGLE "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher()

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            complete=getattr(
                jobs,
                "complete",
                False,
            ),
        )


class SitemapSourceFetcher:
    """Dispatch adapter for careers sites read through their sitemap.

    ``source_account`` is the site's host. Each posting's page is read
    once and kept in the shared reading store; the sitemap is the whole
    board, so a read is complete.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_sitemap_jobs,
        clock: Clock = utc_now,
        source_type: SourceType = SourceType.JOBPOSTING_SITEMAP,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._source_type = source_type

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one site's postings."""

        if (
            source.source_type
            != self._source_type
        ):
            raise ValueError(
                (
                    "SitemapSourceFetcher "
                    f"requires a {self._source_type.name} "
                    "SourceDefinition."
                )
            )

        extra = (
            {"source": self._source_type.value}
            if self._source_type != SourceType.JOBPOSTING_SITEMAP
            else {}
        )

        jobs = self._fetcher(
            host=source.source_account,
            company_name=source.company_name,
            should_fetch_detail=(
                build_detail_predicate(
                    source=self._source_type.value,
                    company_name=(
                        source.company_name
                    ),
                )
            ),
            **extra,
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            complete=getattr(
                jobs,
                "complete",
                True,
            ),
        )


class SuccessFactorsSourceFetcher:
    """Dispatch adapter for SuccessFactors careers sites: one job feed a board (DIS-08)."""

    def __init__(
        self,
        *,
        fetcher: Callable[..., tuple] = fetch_successfactors_jobs,
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = validator_lookup

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Read one company's whole job feed."""

        if source.source_type != SourceType.SUCCESSFACTORS:
            raise ValueError(
                "SuccessFactorsSourceFetcher requires a SUCCESSFACTORS SourceDefinition."
            )

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        jobs, unchanged, validators = self._fetcher(
            source_account=source.source_account,
            company_name=source.company_name,
            validators=(
                self._validator_lookup(source)
                if self._validator_lookup is not None
                else CacheValidators()
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=validators.last_modified,
        )


class ListedBoardSourceFetcher:
    """Dispatch adapter for boards read as one list (BambooHR, Rippling, Paylocity, ClearCompany, Teamtailor, Pinpoint, JazzHR, Recruitee;
    ApplicantPro, CareerPlug, Trakstar, ApplicantStack, Freshteam, TriNet Hire, Polymer; DIS-09).

    Descriptions are fetched only for titles the gate could pass, and kept
    between polls in the shared reading store.
    """

    def __init__(
        self,
        source_type: SourceType,
        *,
        fetcher: Callable[..., list],
        clock: Clock = utc_now,
    ) -> None:
        self._source_type = source_type
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Read every posting on one board."""

        if source.source_type != self._source_type:
            raise ValueError(
                f"This fetcher reads {self._source_type.value} boards, not {source.source_type.value}."
            )

        jobs = self._fetcher(
            source_account=source.source_account,
            company_name=source.company_name,
            should_fetch_detail=build_detail_predicate(
                source=self._source_type.value,
                company_name=source.company_name,
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            # A reader that may have stopped short says so (Teamtailor's
            # guard); nothing is closed on such a read.
            complete=getattr(
                jobs,
                "complete",
                True,
            ),
        )


class GemSourceFetcher:
    """Dispatch adapter for jobs.gem.com boards: one request a board."""

    def __init__(
        self,
        *,
        fetcher=fetch_gem_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch every post on one Gem board."""

        if (
            source.source_type
            != SourceType.GEM
        ):
            raise ValueError(
                (
                    "GemSourceFetcher "
                    "requires a GEM "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class AvatureSourceFetcher:
    """Dispatch adapter for Avature-hosted employer boards.

    ``source_account`` is the portal base URL rather than a tenant
    slug. Avature portals are served from the employer's own domain --
    Two Sigma's is ``careers.twosigma.com/careers`` -- and carry no
    slug to key on, so the URL is the only stable identifier there is.

    ``company_name`` is used, unlike the multi-employer lanes: one
    portal is one employer, and the postings do not name them.

    Unconditional: the listing is served ``no-store, no-cache`` and its
    ``Last-Modified`` is the moment of the request, so there is no
    validator worth replaying.
    """

    def __init__(
        self,
        *,
        fetcher=fetch_avature_jobs,
        clock: Clock = utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch every public posting on one Avature portal."""

        if (
            source.source_type
            != SourceType.AVATURE
        ):
            raise ValueError(
                (
                    "AvatureSourceFetcher "
                    "requires an AVATURE "
                    "SourceDefinition."
                )
            )

        jobs = self._fetcher(
            source_account=(
                source.source_account
            ),
            company_name=(
                source.company_name
            ),
            should_fetch_detail=(
                build_detail_predicate(
                    source="avature",
                    company_name=(
                        source.company_name
                    ),
                )
            ),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class EightfoldSourceFetcher:
    """Dispatch adapter for Eightfold-hosted career sites.

    Descriptions live behind a per-posting request, so the gate is run
    on titles first and only survivors earn one. On Netflix that is 79
    of 501, which is the difference between one poll and five hundred
    extra requests against someone else's server.
    """

    def __init__(
        self,
        *,
        fetcher: EightfoldFetcher = (
            fetch_eightfold_jobs
        ),
        clock: Clock = utc_now,
        predicate_factory=None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._predicate_factory = (
            predicate_factory
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one Eightfold tenant."""

        if (
            source.source_type
            != SourceType.EIGHTFOLD
        ):
            raise ValueError(
                (
                    "EightfoldSourceFetcher "
                    "requires an EIGHTFOLD "
                    "SourceDefinition."
                )
            )

        predicate = None

        if self._predicate_factory is not None:
            predicate = (
                self._predicate_factory(
                    source=(
                        SourceType.EIGHTFOLD
                        .value
                    ),
                    company_name=(
                        source.company_name
                    ),
                )
            )

        jobs = self._fetcher(
            source.source_host
            or source.source_account,
            source.company_name,
            domain=source.source_account,
            should_fetch_detail=predicate,
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class EightfoldPcsxSourceFetcher:
    """Dispatch adapter for Eightfold PCSX-hosted career sites.

    Amdocs is the tenant that led to this: their board answers with a
    403 under the classic Eightfold route, because it runs the newer
    product line under /api/pcsx/ with different response shapes
    entirely. Same predicated-detail approach as the classic adapter.
    """

    def __init__(
        self,
        *,
        fetcher: EightfoldPcsxFetcher = (
            fetch_eightfold_pcsx_jobs
        ),
        clock: Clock = utc_now,
        predicate_factory=None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._predicate_factory = (
            predicate_factory
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one Eightfold PCSX tenant."""

        if (
            source.source_type
            != SourceType.EIGHTFOLD_PCSX
        ):
            raise ValueError(
                (
                    "EightfoldPcsxSourceFetcher "
                    "requires an "
                    "EIGHTFOLD_PCSX "
                    "SourceDefinition."
                )
            )

        predicate = None

        if self._predicate_factory is not None:
            predicate = (
                self._predicate_factory(
                    source=(
                        SourceType
                        .EIGHTFOLD_PCSX
                        .value
                    ),
                    company_name=(
                        source.company_name
                    ),
                )
            )

        jobs = self._fetcher(
            source.source_host
            or source.source_account,
            source.company_name,
            domain=source.source_account,
            should_fetch_detail=predicate,
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
        )


class SimplifySourceFetcher:
    """Dispatch adapter for the curated new-grad feed.

    This lane spans many employers rather than one, so company identity
    comes from each entry rather than from the source definition.

    These feeds are the catalog's largest download, so the HTTP
    validators from the previous poll are replayed and an unchanged feed
    costs one 304 with no body.
    """

    def __init__(
        self,
        *,
        fetcher: SimplifyFetcher = (
            fetch_simplify_jobs
        ),
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
        verifier: (
            Callable[
                [Sequence[CanonicalJob]],
                list[CanonicalJob],
            ]
            | None
        ) = None,
        read_directly_factory: (
            Callable[
                [],
                Callable[[str], bool],
            ]
            | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = (
            validator_lookup
        )

        # Reads each posting's employer page so the gate judges it on
        # what the employer says, not on the feed's placeholder.
        self._verifier = verifier

        # Answers, per poll, whether ACE already reads the board a
        # posting is on -- so only those postings leave the feed lane.
        self._read_directly_factory = read_directly_factory

    def _validators(
        self,
        source: SourceDefinition,
    ):
        """Return the validators remembered for this source."""

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        if self._validator_lookup is None:
            return CacheValidators()

        return self._validator_lookup(
            source
        )

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one curated listing feed."""

        if (
            source.source_type
            != SourceType.SIMPLIFY
        ):
            raise ValueError(
                (
                    "SimplifySourceFetcher "
                    "requires a SIMPLIFY "
                    "SourceDefinition."
                )
            )

        jobs, unchanged, validators = (
            self._fetcher(
                source_account=(
                    source.source_account
                ),
                company_name=(
                    source.company_name
                ),
                validators=(
                    self._validators(
                        source
                    )
                ),
                read_directly=(
                    self._read_directly_factory()
                    if self._read_directly_factory
                    is not None
                    else None
                ),
            )
        )

        if (
            not unchanged
            and jobs
            and self._verifier is not None
        ):
            jobs = self._verifier(
                jobs
            )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=(
                validators.last_modified
            ),
        )


class ZapplySourceFetcher:
    """Dispatch adapter for Zapply's public new grad list (DIS-12).

    Like the curated feed it spans many employers; each row carries its
    own. Its copies are pointers, judged on the employer's own page where
    ACE can read it, and dropped while ACE reads the board directly. A
    copy linked by zapply's own link is never handed to the page check:
    ACE never opens a zapply link itself.
    """

    def __init__(
        self,
        *,
        fetcher: Callable[..., tuple] = fetch_zapply_jobs,
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
        verifier: (
            Callable[
                [Sequence[CanonicalJob]],
                list[CanonicalJob],
            ]
            | None
        ) = None,
        read_directly_factory: (
            Callable[
                [],
                Callable[[str], bool],
            ]
            | None
        ) = None,
        held: (
            Callable[
                [Sequence[ZapplyRow]],
                set[str],
            ]
            | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = validator_lookup
        self._verifier = verifier
        self._read_directly_factory = read_directly_factory
        self._held = held

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Read Zapply's list once."""

        if source.source_type != SourceType.ZAPPLY:
            raise ValueError(
                "ZapplySourceFetcher requires a ZAPPLY SourceDefinition."
            )

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        jobs, unchanged, validators = self._fetcher(
            source_account=source.source_account,
            company_name=source.company_name,
            validators=(
                self._validator_lookup(source)
                if self._validator_lookup is not None
                else CacheValidators()
            ),
            read_directly=(
                self._read_directly_factory()
                if self._read_directly_factory is not None
                else None
            ),
            held=self._held,
        )

        if (
            not unchanged
            and jobs
            and self._verifier is not None
        ):
            pointers = [
                job
                for job in jobs
                if is_zapply_link(
                    job.official_url
                )
            ]

            checkable = [
                job
                for job in jobs
                if not is_zapply_link(
                    job.official_url
                )
            ]

            jobs = [
                *(
                    self._verifier(
                        checkable
                    )
                    if checkable
                    else []
                ),
                *pointers,
            ]

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=validators.last_modified,
        )


class WorkableFeedSourceFetcher:
    """Dispatch adapter for Workable's public job file (DIS-05).

    One file of every posting on Workable's own job board. Its copies are
    pointers like Simplify's: kept only for a US posting the gate could pass
    whose shortcode ACE does not already hold open from the employer's
    Workable board or another list, and never handed to the employer-page
    check, since the file carries the employer's whole description and ACE
    never opens a Workable posting page for a copy.
    """

    def __init__(
        self,
        *,
        fetcher: Callable[..., tuple] = fetch_workable_feed_jobs,
        clock: Clock = utc_now,
        validator_lookup: (
            ValidatorLookup | None
        ) = None,
        could_pass: (
            Callable[[str, str], bool] | None
        ) = None,
        held: (
            Callable[[set[str]], set[str]] | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._validator_lookup = validator_lookup
        self._could_pass = could_pass
        self._held = held

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Read Workable's file once."""

        if source.source_type != SourceType.WORKABLE_FEED:
            raise ValueError(
                "WorkableFeedSourceFetcher requires a WORKABLE_FEED SourceDefinition."
            )

        from backend.app.adapters.http_cache import (
            CacheValidators,
        )

        jobs, unchanged, validators, stats = self._fetcher(
            could_pass=(
                self._could_pass
                if self._could_pass is not None
                else _feed_title_could_pass()
            ),
            held=self._held,
            validators=(
                self._validator_lookup(source)
                if self._validator_lookup is not None
                else CacheValidators()
            ),
        )

        if not unchanged:
            _WORKABLE_FEED_LOG.info(
                "workable_feed_read download_seconds=%.1f compressed_bytes=%d postings=%d us_kept_type=%d could_pass=%d held=%d copies=%d",
                stats.download_seconds,
                stats.compressed_bytes,
                stats.postings,
                stats.us_kept_type,
                stats.could_pass,
                stats.held,
                stats.copies,
            )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            unchanged=unchanged,
            etag=validators.etag,
            last_modified=validators.last_modified,
        )


_WORKABLE_FEED_LOG = logging.getLogger(
    "ace.scheduler.workable_feed"
)


class FreehireCopiesSourceFetcher:
    """Dispatch adapter for FreeHire's Workday postings (owner, 2026-12-07).

    Copies are pointers like Simplify's: kept only for a posting whose title
    could pass, on a Workday board ACE does not read directly now, whose
    requisition ACE does not already hold open. Never handed to the
    employer-page check: the copy carries FreeHire's description, and ACE
    sends Workday no request for a copy.
    """

    def __init__(
        self,
        *,
        fetcher: Callable[..., tuple] = fetch_freehire_copies,
        clock: Clock = utc_now,
        could_pass: (
            Callable[[str, str], bool] | None
        ) = None,
        read_directly_factory: (
            Callable[[], Callable[[str], bool]] | None
        ) = None,
        held: (
            Callable[[dict[str, tuple[str, set[str]]]], set[str]] | None
        ) = None,
        names: (
            Callable[[], dict[str, str]] | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._could_pass = could_pass
        self._read_directly_factory = read_directly_factory
        self._held = held
        self._names = names

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Read FreeHire's Workday postings once."""

        if source.source_type != SourceType.FREEHIRE:
            raise ValueError(
                "FreehireCopiesSourceFetcher requires a FREEHIRE SourceDefinition."
            )

        jobs, stats = self._fetcher(
            could_pass=(
                self._could_pass
                if self._could_pass is not None
                else _copy_title_could_pass(FREEHIRE_SOURCE)
            ),
            read_directly=(
                self._read_directly_factory()
                if self._read_directly_factory is not None
                else None
            ),
            held=self._held,
            names=self._names,
        )

        _FREEHIRE_COPIES_LOG.info(
            "freehire_copies_read requests=%d postings=%d unlinked=%d could_pass=%d read_directly=%d held=%d copies=%d complete=%d",
            stats.requests,
            stats.postings,
            stats.unlinked,
            stats.could_pass,
            stats.read_directly,
            stats.held,
            stats.copies,
            int(stats.complete),
        )

        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=self._clock(),
            jobs=tuple(
                jobs
            ),
            complete=stats.complete,
        )


_FREEHIRE_COPIES_LOG = logging.getLogger(
    "ace.scheduler.freehire_copies"
)


# NLx is read whole (three days back, closing what it lacks) once a day; the
# hourly reads in between take today's postings and close nothing.
NLX_FULL_READ_EVERY = timedelta(
    hours=24,
)


class NlxCopiesSourceFetcher:
    """Dispatch adapter for NLx's newest software postings (owner, 2026-12-12).

    Copies are pointers like FreeHire's: kept only for a US posting whose
    title could pass, of an employer whose own board ACE does not read now,
    that ACE does not already hold open. Linked through NLx's job page,
    never handed to the employer-page check, never counted as coverage.
    """

    def __init__(
        self,
        *,
        fetcher: Callable[..., tuple] = fetch_nlx_copies,
        clock: Clock = utc_now,
        could_pass: (
            Callable[[str, str], bool] | None
        ) = None,
        read_directly_factory: (
            Callable[[], Callable[[str], bool]] | None
        ) = None,
        held: (
            Callable[[dict[str, tuple[str, str, str]]], set[str]] | None
        ) = None,
        names_factory: (
            Callable[[], Callable[[str], str | None]] | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._could_pass = could_pass
        self._read_directly_factory = read_directly_factory
        self._held = held
        self._names_factory = names_factory
        # The last whole read in this process: the first read after a
        # start is whole.
        self._last_full: datetime | None = None

    def __call__(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Read NLx's newest postings once."""

        if source.source_type != SourceType.NLX:
            raise ValueError(
                "NlxCopiesSourceFetcher requires an NLX SourceDefinition."
            )

        moment = self._clock()
        full = (
            self._last_full is None
            or moment - self._last_full >= NLX_FULL_READ_EVERY
        )

        jobs, stats = self._fetcher(
            could_pass=(
                self._could_pass
                if self._could_pass is not None
                else _copy_title_could_pass(NLX_SOURCE)
            ),
            full=full,
            now=moment,
            read_directly=(
                self._read_directly_factory()
                if self._read_directly_factory is not None
                else None
            ),
            held=self._held,
            ace_name=(
                self._names_factory()
                if self._names_factory is not None
                else None
            ),
        )

        if full and stats.complete:
            self._last_full = moment

        _NLX_COPIES_LOG.info(
            "nlx_copies_read full=%d requests=%d pages=%d postings=%d abroad=%d unlinked=%d could_pass=%d read_directly=%d held=%d copies=%d complete=%d oldest_day=%s retries=%d",
            int(full),
            stats.requests,
            stats.pages,
            stats.postings,
            stats.abroad,
            stats.unlinked,
            stats.could_pass,
            stats.read_directly,
            stats.held,
            stats.copies,
            int(stats.complete),
            stats.oldest_day or "-",
            stats.retries,
        )

        # An hour with nothing new to keep is not a failure: ACE stores an
        # empty read as "unchanged" rather than refusing it, and closes
        # nothing.
        return FetchedSourceSnapshot(
            source_definition=source,
            detected_at=moment,
            jobs=tuple(
                jobs
            ),
            complete=stats.complete,
            unchanged=not jobs,
        )


_NLX_COPIES_LOG = logging.getLogger(
    "ace.scheduler.nlx_copies"
)


def _copy_title_could_pass(
    source: str,
) -> Callable[[str, str], bool]:
    """The gate's title test for one read of a list, remembered per title."""

    from functools import lru_cache

    @lru_cache(maxsize=20_000)
    def could_pass(
        title: str,
        company: str,
    ) -> bool:
        return build_detail_predicate(
            source=source,
            company_name=company,
        )(
            title
        )

    return could_pass


def _workday_board_names() -> dict[str, str]:
    """ACE's own name for each Workday board it holds, by board in lower case."""

    from sqlalchemy import select

    from backend.app.db.models import (
        JobSourceRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    with SessionLocal() as session:
        return {
            account.lower(): name
            for account, name in session.execute(
                select(
                    JobSourceRecord.source_account,
                    JobSourceRecord.company_name,
                ).where(
                    JobSourceRecord.source_type == SourceType.WORKDAY.value,
                )
            ).all()
            if name
        }


def _held_workday_requisitions(
    candidates: dict[str, tuple[str, set[str]]],
) -> set[str]:
    """The FreeHire copies whose posting ACE already holds open.

    By board and requisition: from the employer's own Workday board, or as a
    Simplify copy (by its link) or a zapply copy (by its link code). Read once
    per poll, in a short session of its own.
    """

    from collections import defaultdict
    from urllib.parse import urlsplit

    from sqlalchemy import func, select

    from backend.app.adapters.zapply import (
        workday_posting,
        workday_requisitions,
    )
    from backend.app.db.models import (
        JobRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )
    from backend.app.discovery.detector import (
        detect_source_from_url,
    )

    boards = sorted({board.lower() for board, _requisitions in candidates.values()})

    open_requisitions: dict[str, set[str]] = defaultdict(set)

    if not boards:
        return set()

    with SessionLocal() as session:
        for start in range(0, len(boards), 500):
            for account, external_id in session.execute(
                select(
                    JobRecord.source_account,
                    JobRecord.external_id,
                ).where(
                    JobRecord.source == SourceType.WORKDAY.value,
                    func.lower(JobRecord.source_account).in_(boards[start:start + 500]),
                    JobRecord.is_active.is_(True),
                )
            ).all():
                open_requisitions[account.lower()].update(
                    workday_requisitions(external_id)
                )

        for (url,) in session.execute(
            select(
                JobRecord.official_url,
            ).where(
                JobRecord.source == SourceType.SIMPLIFY.value,
                JobRecord.is_active.is_(True),
                JobRecord.official_url.ilike("%.myworkday%"),
            )
        ).all():
            detected = detect_source_from_url(url)
            if detected is not None and detected.source_type == SourceType.WORKDAY:
                open_requisitions[detected.source_account.lower()].update(
                    workday_requisitions(urlsplit(url).path)
                )

        for (url,) in session.execute(
            select(
                JobRecord.official_url,
            ).where(
                JobRecord.source == SourceType.ZAPPLY.value,
                JobRecord.is_active.is_(True),
                JobRecord.official_url.ilike("%/workday-%"),
            )
        ).all():
            code = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
            found = workday_posting(code, boards)
            if found is not None:
                board, requisition = found
                open_requisitions[board.lower()].add(requisition.lower())

    return {
        key
        for key, (board, requisitions) in candidates.items()
        if requisitions & open_requisitions[board.lower()]
    }


def _employer_boards(
    *,
    since: datetime | None = None,
) -> list[tuple[str, str]]:
    """(company name, source type) of each enabled employer board.

    Read within ``since`` when it is given. Lists that copy many employers
    are left out. Read in a short session of its own.
    """

    from sqlalchemy import and_, select

    from backend.app.coverage.companies import (
        MULTI_EMPLOYER_SOURCES,
    )
    from backend.app.db.models import (
        JobSourceRecord,
        SourceState,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    copies = sorted(MULTI_EMPLOYER_SOURCES | {NLX_SOURCE})

    with SessionLocal() as session:
        return [
            (name, source_type)
            for name, source_type, read_at in session.execute(
                select(
                    JobSourceRecord.company_name,
                    JobSourceRecord.source_type,
                    SourceState.last_success_at,
                )
                .outerjoin(
                    SourceState,
                    and_(
                        SourceState.source == JobSourceRecord.source_type,
                        SourceState.source_account == JobSourceRecord.source_account,
                    ),
                )
                .where(
                    JobSourceRecord.enabled.is_(True),
                    JobSourceRecord.source_type.notin_(copies),
                )
                .order_by(JobSourceRecord.id)
            ).all()
            if name
            and (
                since is None
                or (read_at is not None and _aware(read_at) >= since)
            )
        ]


def _nlx_read_directly(
    *,
    now: Callable[[], datetime] = utc_now,
) -> Callable[[str], bool]:
    """Whether ACE reads an NLx employer's own board now, by company name.

    An enabled board of the same company read within
    ``READ_DIRECTLY_WITHIN``, the rule FreeHire's copies use: a Workday
    board in a Workday stop is not read, so its employer's copies stay.
    """

    keys: set[str] = set()

    for name, _source_type in _employer_boards(
        since=now() - READ_DIRECTLY_WITHIN,
    ):
        keys |= nlx_company_keys(name)

    def read_directly(
        company: str,
    ) -> bool:
        return bool(
            nlx_company_keys(company) & keys
        )

    return read_directly


def _nlx_ace_names() -> Callable[[str], str | None]:
    """ACE's own name for a company it has an enabled board for, else None."""

    by_key: dict[str, str] = {}

    for name, _source_type in _employer_boards():
        for key in nlx_company_keys(name):
            by_key.setdefault(key, name)

    def ace_name(
        company: str,
    ) -> str | None:
        for key in sorted(nlx_company_keys(company), key=len, reverse=True):
            if key in by_key:
                return by_key[key]
        return None

    return ace_name


def _held_nlx_postings(
    candidates: dict[str, tuple[str, str, str]],
) -> set[str]:
    """The NLx copies whose posting ACE already holds open.

    The same company and the same requisition (a stored requisition, an
    identifier, or a Workday path ending in it), from any reader but NLx
    itself; only a posting NLx gives no requisition for is matched by its
    title, since an employer posts many roles under one title (Capital
    One's "Full-stack Engineer 4"). Read once per poll, in a short session
    of its own.
    """

    from collections import defaultdict

    from sqlalchemy import select

    from backend.app.adapters.nlx_copies import (
        same_company,
    )
    from backend.app.adapters.zapply import (
        workday_requisitions,
    )
    from backend.app.db.models import (
        JobRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    def title_key(
        title: str,
    ) -> str:
        return " ".join(
            title.lower().split()
        )

    names = sorted({company for company, _requisition, _title in candidates.values()})

    if not names:
        return set()

    held_by_name: dict[str, list[tuple[str, set[str], str]]] = defaultdict(list)

    with SessionLocal() as session:
        for start in range(0, len(names), 500):
            for company, requisition_id, external_id, title in session.execute(
                select(
                    JobRecord.company,
                    JobRecord.requisition_id,
                    JobRecord.external_id,
                    JobRecord.title,
                ).where(
                    JobRecord.company.in_(names[start:start + 500]),
                    JobRecord.is_active.is_(True),
                    JobRecord.source != NLX_SOURCE,
                )
            ).all():
                requisitions = {
                    value.strip().lower()
                    for value in (requisition_id or "", external_id or "")
                    if value.strip()
                } | workday_requisitions(external_id or "")
                held_by_name[company].append(
                    (company, requisitions, title_key(title or ""))
                )

    held: set[str] = set()

    for key, (company, requisition, title) in candidates.items():
        wanted = requisition.strip().lower()
        for other, requisitions, other_title in held_by_name.get(company, ()):
            if not same_company(company, other):
                continue
            if (wanted in requisitions) if wanted else (bool(title) and title_key(title) == other_title):
                held.add(key)
                break

    return held


def _feed_title_could_pass() -> Callable[[str, str], bool]:
    """The gate's title test for one read of a file, remembered per title.

    A file of hundreds of thousands of postings repeats its titles; the
    same test the Workday detail fetch uses, so skipping a title cannot
    change an outcome.
    """

    from functools import lru_cache

    @lru_cache(maxsize=200_000)
    def could_pass(
        title: str,
        company: str,
    ) -> bool:
        return build_detail_predicate(
            source=WORKABLE_FEED_SOURCE,
            company_name=company,
        )(
            title
        )

    return could_pass


def _held_workable_postings(
    codes: set[str],
) -> set[str]:
    """The shortcodes ACE holds open from a Workable board or another list.

    A posting read from the employer's own Workable board carries its
    shortcode as its identifier; a Simplify or Zapply copy names it in its
    link. Read once per file, in a short session of its own.
    """

    from sqlalchemy import select

    from backend.app.coverage.companies import (
        MULTI_EMPLOYER_SOURCES,
    )
    from backend.app.db.models import (
        JobRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    wanted = sorted(
        code.upper()
        for code in codes
    )

    held: set[str] = set()

    with SessionLocal() as session:
        for start in range(0, len(wanted), 1000):
            held.update(
                str(external_id).upper()
                for (external_id,) in session.execute(
                    select(
                        JobRecord.external_id,
                    ).where(
                        JobRecord.source == SourceType.WORKABLE.value,
                        JobRecord.external_id.in_(
                            wanted[start:start + 1000]
                        ),
                        JobRecord.is_active.is_(True),
                    )
                ).all()
            )

        others = sorted(
            MULTI_EMPLOYER_SOURCES - {WORKABLE_FEED_SOURCE}
        )

        lookup = set(wanted)

        for (url,) in session.execute(
            select(
                JobRecord.official_url,
            ).where(
                JobRecord.source.in_(others),
                JobRecord.is_active.is_(True),
                JobRecord.official_url.like("%workable.com/%"),
            )
        ).all():
            code = workable_posting_code(url)
            if code is not None and code in lookup:
                held.add(code)

    return held


class SourceDispatcher:
    """Dispatch configured sources to provider-specific fetch handlers."""

    def __init__(
        self,
        handlers: Mapping[
            SourceType,
            SourceFetchHandler,
        ],
    ) -> None:
        self._handlers = dict(
            handlers
        )

    @property
    def supported_source_types(
        self,
    ) -> frozenset[
        SourceType
    ]:
        """Return source types currently supported by this dispatcher."""

        return frozenset(
            self._handlers
        )

    def fetch(
        self,
        source: SourceDefinition,
    ) -> FetchedSourceSnapshot:
        """Fetch one configured source using its registered handler."""

        try:
            handler = self._handlers[
                source.source_type
            ]

        except KeyError as exc:
            raise UnsupportedSourceTypeError(
                (
                    "No source fetch handler "
                    "registered for "
                    f"{source.source_type.value!r}."
                )
            ) from exc

        result = handler(
            source
        )

        if (
            result.source_definition
            != source
        ):
            raise ValueError(
                (
                    "Source fetch handler returned "
                    "a snapshot for a different "
                    "source definition."
                )
            )

        return result


# How long a source may go without an unconditional fetch. Bounds how
# long a stale validator could hide real changes.
FULL_REFETCH_INTERVAL = timedelta(
    hours=6
)


# A board ACE has not read within this long is not counted as read
# directly: a list's copy of its postings stays until ACE reads it again
# (2026-11-18). Before, every registered board counted, so while Workday
# refused ACE no copy of a Workday posting reached ACE from any list.
READ_DIRECTLY_WITHIN = timedelta(
    hours=6,
)


def _held_by_employer(
    rows: Sequence[ZapplyRow],
) -> set[str]:
    """The zapply link codes whose posting ACE holds open from the employer.

    For rows zapply alone can link: a Workday row by its board and
    requisition, an Apple, ByteDance, Eightfold or Oracle row by its
    identifier. Read once per list poll, in a short session of its own.
    """

    from collections import defaultdict

    from sqlalchemy import select

    from backend.app.db.models import (
        JobRecord,
        JobSourceRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    held: set[str] = set()

    with SessionLocal() as session:
        boards = [
            account
            for (account,) in session.execute(
                select(
                    JobSourceRecord.source_account,
                ).where(
                    JobSourceRecord.source_type == SourceType.WORKDAY.value,
                    JobSourceRecord.enabled.is_(True),
                )
            ).all()
        ]

        on_workday = {
            row.code: found
            for row in rows
            if (found := workday_posting(row.code, boards)) is not None
        }

        if on_workday:
            requisitions: dict[str, set[str]] = defaultdict(set)

            for account, external_id in session.execute(
                select(
                    JobRecord.source_account,
                    JobRecord.external_id,
                ).where(
                    JobRecord.source == SourceType.WORKDAY.value,
                    JobRecord.source_account.in_(
                        sorted({board for board, _req in on_workday.values()})
                    ),
                    JobRecord.is_active.is_(True),
                )
            ).all():
                requisitions[account.lower()].update(
                    workday_requisitions(
                        external_id
                    )
                )

            held.update(
                code
                for code, (board, requisition) in on_workday.items()
                if requisition in requisitions[board.lower()]
            )

        by_id = {
            row.code: found
            for row in rows
            if (found := posting_id(row.code)) is not None
        }

        if by_id:
            present = {
                (
                    source_name,
                    external_id.lower(),
                )
                for source_name, external_id in session.execute(
                    select(
                        JobRecord.source,
                        JobRecord.external_id,
                    ).where(
                        JobRecord.source.in_(
                            sorted({name for names, _id in by_id.values() for name in names})
                        ),
                        JobRecord.external_id.in_(
                            sorted({identifier for _names, identifier in by_id.values()})
                        ),
                        JobRecord.is_active.is_(True),
                    )
                ).all()
            }

            held.update(
                code
                for code, (names, identifier) in by_id.items()
                if any(
                    (name, identifier.lower()) in present
                    for name in names
                )
            )

    return held


def _employer_page_worth_reading(
    job: CanonicalJob,
) -> bool:
    """A list copy's page is read only on the employer's own site."""

    return not is_zapply_link(
        job.official_url
    ) and _title_could_pass(
        job
    )


def _registered_board_check(
    *,
    now: Callable[[], datetime] = utc_now,
) -> Callable[[str], bool]:
    """Whether ACE reads the board a posting link names.

    Registered, switched on and read within ``READ_DIRECTLY_WITHIN`` --
    not merely readable. Loaded once per feed poll, in a short session of
    its own.
    """

    from sqlalchemy import and_, select

    from backend.app.db.models import (
        JobSourceRecord,
        SourceState,
    )
    from backend.app.db.session import (
        SessionLocal,
    )
    from backend.app.discovery.detector import (
        detect_source_from_url,
    )

    since = now() - READ_DIRECTLY_WITHIN

    with SessionLocal() as session:
        registered = {
            (
                source_type,
                source_account.lower(),
            )
            for source_type, source_account, read_at in session.execute(
                select(
                    JobSourceRecord.source_type,
                    JobSourceRecord.source_account,
                    SourceState.last_success_at,
                )
                .outerjoin(
                    SourceState,
                    and_(
                        SourceState.source
                        == JobSourceRecord.source_type,
                        SourceState.source_account
                        == JobSourceRecord.source_account,
                    ),
                )
                .where(
                    JobSourceRecord.enabled.is_(True),
                )
            ).all()
            if read_at is not None
            and _aware(read_at) >= since
        }

    def read_directly(
        url: str,
    ) -> bool:
        detected = detect_source_from_url(
            url
        )

        return detected is not None and (
            detected.source_type.value,
            detected.source_account.lower(),
        ) in registered

    return read_directly


def _is_workday_page(
    url: str,
) -> bool:
    """Whether a link is on a Workday career site."""

    from urllib.parse import urlsplit

    host = (
        urlsplit(url).hostname
        or ""
    ).lower()

    return host.endswith(
        (".myworkdayjobs.com", ".myworkdaysite.com")
    )


def _workday_page_pace(
    url: str,
):
    """Workday's page pace for a link on a Workday career site, else None."""

    return (
        WORKDAY_PAGE_PACE
        if _is_workday_page(url)
        else None
    )


def _workday_page_held(
    url: str,
) -> bool:
    """Whether a Workday page waits for a later poll.

    Always, since 2026-11-19: the employer-page check reads with its own
    client, not the Workday reader's (standard cipher list, stop at the
    first bot check), and while Workday answers, ACE reads those boards
    directly, so their list copies are dropped. Before that, a Workday page
    waited while Workday was paused or refusing: at one request a minute,
    a poll with a hundred pages due would hold the whole feed for hours
    (measured 2026-11-18, the first minutes after the sitemap release).
    """

    return _is_workday_page(
        url
    )


def _aware(
    moment: datetime,
) -> datetime:
    """A stored time as an aware UTC time (SQLite hands back naive ones)."""

    return (
        moment
        if moment.tzinfo is not None
        else moment.replace(
            tzinfo=timezone.utc,
        )
    )


def _title_could_pass(
    job: CanonicalJob,
) -> bool:
    """Whether a feed posting's page is worth reading at all.

    The same title test the Workday detail fetch uses: a posting the
    gate rejects on its title alone is rejected whatever its page says.
    """

    return build_detail_predicate(
        source=job.source,
        company_name=job.company,
    )(
        job.title
    )


def _stored_descriptions(
    source: SourceDefinition,
) -> dict[str, tuple[str, str]]:
    """What ACE already holds for each posting of one source.

    Each posting's location and description, by its identifier, for a
    reader that would otherwise fetch every posting's own page on every
    poll. Read in its own short session, like the validators.
    """

    from sqlalchemy import (
        select,
    )

    from backend.app.db.models import (
        JobRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    with SessionLocal() as session:
        rows = session.execute(
            select(
                JobRecord.external_id,
                JobRecord.location,
                JobRecord.description,
            ).where(
                JobRecord.source
                == source.source_type.value,
                JobRecord.source_account
                == source.source_account,
                JobRecord.description != "",
            )
        ).all()

    return {
        external_id: (
            location,
            description,
        )
        for external_id, location, description in rows
    }


def _stored_posted_dates(
    source: SourceDefinition,
) -> dict[str, datetime]:
    """The posted day ACE holds for each active posting of one source.

    Read in its own short session, before any request, like the
    validators.
    """

    from sqlalchemy import (
        select,
    )

    from backend.app.db.models import (
        JobRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    with SessionLocal() as session:
        rows = session.execute(
            select(
                JobRecord.external_id,
                JobRecord.posted_at,
            ).where(
                JobRecord.source
                == source.source_type.value,
                JobRecord.source_account
                == source.source_account,
                JobRecord.is_active.is_(True),
                JobRecord.posted_at.is_not(None),
            )
        ).all()

    return {
        external_id: posted_at
        for external_id, posted_at in rows
    }


def _stored_workday_details(
    source: SourceDefinition,
) -> dict[str, object]:
    """What ACE holds for each active posting of one Workday board.

    Read in its own short session, before any request, like the posted
    days. A job API read reuses only postings with a stored description; a
    sitemap read, which names a posting by its link alone, hands back every
    posting ACE holds as ACE holds it, title included.
    """

    from sqlalchemy import (
        select,
    )

    from backend.app.adapters.workday import (
        StoredDetail,
    )
    from backend.app.db.models import (
        JobRecord,
    )
    from backend.app.db.session import (
        SessionLocal,
    )

    with SessionLocal() as session:
        rows = session.execute(
            select(
                JobRecord.external_id,
                JobRecord.description,
                JobRecord.location,
                JobRecord.posted_at,
                JobRecord.requisition_id,
                JobRecord.official_url,
                JobRecord.title,
            ).where(
                JobRecord.source
                == source.source_type.value,
                JobRecord.source_account
                == source.source_account,
                JobRecord.is_active.is_(True),
            )
        ).all()

    return {
        external_id: StoredDetail(
            description=description or "",
            location=location or "",
            posted_at=posted_at,
            requisition_id=requisition_id,
            official_url=official_url or "",
            title=title or "",
        )
        for (
            external_id,
            description,
            location,
            posted_at,
            requisition_id,
            official_url,
            title,
        ) in rows
    }


def _stored_validators(
    source: SourceDefinition,
):
    """Load the HTTP validators remembered for one source.

    Read in its own short session, outside any poll transaction, so a
    lookup can never hold a connection while the network is slow.

    Returns nothing when the source is due a full fetch, which forces an
    unconditional request and re-establishes the truth.
    """

    from backend.app.adapters.http_cache import (
        CacheValidators,
    )
    from backend.app.db.session import (
        SessionLocal,
    )
    from backend.app.persistence.repository import (
        JobRepository,
    )

    with SessionLocal() as session:
        etag, last_modified = (
            JobRepository(
                session
            ).get_http_validators(
                source=(
                    source.source_type.value
                ),
                source_account=(
                    source.source_account
                ),
                force_full_fetch_after=(
                    FULL_REFETCH_INTERVAL
                ),
            )
        )

    return CacheValidators(
        etag=etag,
        last_modified=last_modified,
    )


def build_default_source_dispatcher() -> (
    SourceDispatcher
):
    """Build the production dispatcher for currently supported sources."""

    return SourceDispatcher(
        {
            SourceType.ASHBY: (
                AshbySourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    )
                )
            ),
            SourceType.GREENHOUSE: (
                GreenhouseSourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    )
                )
            ),
            SourceType.LEVER: (
                LeverSourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    )
                )
            ),
            SourceType.SMARTRECRUITERS: (
                SmartRecruitersSourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    )
                )
            ),
            SourceType.WORKDAY: (
                WorkdaySourceFetcher(
                    posted_lookup=(
                        _stored_posted_dates
                    ),
                    detail_lookup=(
                        _stored_workday_details
                    ),
                    hold=HOLDS["workday"],
                )
            ),
            SourceType.AMAZON: (
                AmazonSourceFetcher()
            ),
            SourceType.EIGHTFOLD: (
                EightfoldSourceFetcher(
                    predicate_factory=(
                        build_detail_predicate
                    )
                )
            ),
            SourceType.EIGHTFOLD_PCSX: (
                EightfoldPcsxSourceFetcher(
                    predicate_factory=(
                        build_detail_predicate
                    )
                )
            ),
            SourceType.RIPPLEMATCH: (
                RippleMatchSourceFetcher()
            ),
            SourceType.AVATURE: (
                AvatureSourceFetcher()
            ),
            SourceType.BYTEDANCE: (
                ByteDanceSourceFetcher()
            ),
            SourceType.ORACLE_RECRUITING: (
                OracleRecruitingSourceFetcher()
            ),
            SourceType.WORKABLE: (
                WorkableSourceFetcher()
            ),
            SourceType.IBM: (
                IbmSourceFetcher()
            ),
            SourceType.ATLASSIAN: (
                AtlassianSourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    )
                )
            ),
            SourceType.APPLE: (
                AppleSourceFetcher(
                    known_lookup=(
                        _stored_descriptions
                    )
                )
            ),
            SourceType.SHOPIFY: (
                ShopifySourceFetcher(
                    known_lookup=(
                        _stored_descriptions
                    )
                )
            ),
            SourceType.JIBE: (
                JibeSourceFetcher()
            ),
            SourceType.GEM: (
                GemSourceFetcher()
            ),
            SourceType.ICIMS: (
                SitemapSourceFetcher(
                    source_type=SourceType.ICIMS,
                )
            ),
            SourceType.BAMBOOHR: (
                ListedBoardSourceFetcher(
                    SourceType.BAMBOOHR,
                    fetcher=fetch_bamboohr_jobs,
                )
            ),
            SourceType.RIPPLING: (
                ListedBoardSourceFetcher(
                    SourceType.RIPPLING,
                    fetcher=fetch_rippling_jobs,
                )
            ),
            SourceType.PAYLOCITY: (
                ListedBoardSourceFetcher(
                    SourceType.PAYLOCITY,
                    fetcher=fetch_paylocity_jobs,
                )
            ),
            SourceType.CLEARCOMPANY: (
                ListedBoardSourceFetcher(
                    SourceType.CLEARCOMPANY,
                    fetcher=fetch_clearcompany_jobs,
                )
            ),
            SourceType.TEAMTAILOR: (
                ListedBoardSourceFetcher(
                    SourceType.TEAMTAILOR,
                    fetcher=fetch_teamtailor_jobs,
                )
            ),
            SourceType.PINPOINT: (
                ListedBoardSourceFetcher(
                    SourceType.PINPOINT,
                    fetcher=fetch_pinpoint_jobs,
                )
            ),
            SourceType.JAZZHR: (
                ListedBoardSourceFetcher(
                    SourceType.JAZZHR,
                    fetcher=fetch_jazzhr_jobs,
                )
            ),
            SourceType.RECRUITEE: (
                ListedBoardSourceFetcher(
                    SourceType.RECRUITEE,
                    fetcher=fetch_recruitee_jobs,
                )
            ),
            # Chat 10 readers (DIS-09 part 3).
            **{
                source_type: ListedBoardSourceFetcher(source_type, fetcher=fetcher)
                for source_type, fetcher in (
                    (SourceType.APPLICANTPRO, fetch_applicantpro_jobs),
                    (SourceType.CAREERPLUG, fetch_careerplug_jobs),
                    (SourceType.TRAKSTAR, fetch_trakstar_jobs),
                    (SourceType.APPLICANTSTACK, fetch_applicantstack_jobs),
                    (SourceType.FRESHTEAM, fetch_freshteam_jobs),
                    (SourceType.TRINETHIRE, fetch_trinethire_jobs),
                    (SourceType.POLYMER, fetch_polymer_jobs),
                )
            },
            SourceType.SUCCESSFACTORS: (
                SuccessFactorsSourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    ),
                )
            ),
            SourceType.GOOGLE: (
                GoogleSourceFetcher()
            ),
            SourceType.JOBPOSTING_SITEMAP: (
                SitemapSourceFetcher()
            ),
            SourceType.ZAPPLY: (
                ZapplySourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    ),
                    verifier=EmployerPageVerifier(
                        worth_reading=(
                            _employer_page_worth_reading
                        ),
                        paced=_workday_page_pace,
                        held=_workday_page_held,
                    ),
                    read_directly_factory=(
                        _registered_board_check
                    ),
                    held=_held_by_employer,
                )
            ),
            SourceType.WORKABLE_FEED: (
                WorkableFeedSourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    ),
                    held=_held_workable_postings,
                )
            ),
            SourceType.FREEHIRE: (
                FreehireCopiesSourceFetcher(
                    read_directly_factory=(
                        _registered_board_check
                    ),
                    held=_held_workday_requisitions,
                    names=_workday_board_names,
                )
            ),
            SourceType.NLX: (
                NlxCopiesSourceFetcher(
                    read_directly_factory=(
                        _nlx_read_directly
                    ),
                    held=_held_nlx_postings,
                    names_factory=_nlx_ace_names,
                )
            ),
            SourceType.SIMPLIFY: (
                SimplifySourceFetcher(
                    validator_lookup=(
                        _stored_validators
                    ),
                    verifier=EmployerPageVerifier(
                        worth_reading=(
                            _title_could_pass
                        ),
                        paced=_workday_page_pace,
                        held=_workday_page_held,
                    ),
                    read_directly_factory=(
                        _registered_board_check
                    ),
                )
            ),
        }
    )