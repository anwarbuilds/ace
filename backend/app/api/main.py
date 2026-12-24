"""FastAPI read application for ACE.

This service is deliberately read-only over the database the scheduler
writes.

It does not poll jobs from any ATS, does not evaluate eligibility inline,
and does not send email. Those responsibilities stay with the scheduler
and the notification worker, so the web application cannot become a
second, divergent source of truth.

The independent owner-only company-logo route may fetch public branding from
registered employer pages through its bounded, cached asset service. It never
changes source polling, eligibility, job identity or application records.
"""

import csv
from contextlib import asynccontextmanager
import io
import re
from datetime import (
    datetime,
    timezone,
)
from zoneinfo import ZoneInfo

from fastapi import (
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import (
    RedirectResponse,
    Response,
)
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from pydantic import BaseModel, Field

from backend.app.api.marks import (
    APPLICATION_STATUSES,
    REVIEW_STATES,
    mark_counts,
    set_mark,
)
from backend.app.api.snapshot import Snapshot
from backend.app.coverage.service import (
    add_source,
    coverage as coverage_report,
    sponsorship_refusals,
)
from backend.app.answers.catalogue import (
    aliases_for,
    describe as describe_answer,
)
from backend.app.config import get_settings
from backend.app.applications.parsing import (
    ApplicationParseError,
    parse_applications,
)
from backend.app.applications.service import (
    apply_import,
    list_external_applications,
    preview_import,
    record_external_applications,
)
from backend.app.api.queries import (
    DEFAULT_PAGE_SIZE,
    best_arrivals_by_run,
    get_job,
    MAX_PAGE_SIZE,
    SORT_OPTIONS,
    SORT_SEPARATOR,
    parse_sort,
    JobFilters,
    build_facets,
    build_stats,
    count_jobs,
    last_poll_completed_at,
    list_discovery_runs,
    list_jobs,
)
from backend.app.db.models import (
    ApplicationEventRecord,
    ApplicationAnswerRecord,
    ExtensionAnswerMemoryRecord,
    HistoryEntryRecord,
    JobMarkRecord,
    JobRecord,
)
from backend.app.persistence.openings import (
    OLD_OPENING_DAYS,
)
from backend.app.matching.parsing import (
    ResumeParseError,
    extract_resume_text,
)
from backend.app.matching.service import (
    get_active_resume,
    rescore_corpus,
    skills_gap,
    store_resume,
)


# A resume is a few pages. Anything larger is not one, and reading it
# whole would let one request hold the server's memory.
MAX_RESUME_BYTES = 5 * 1024 * 1024


# One definition, shared with the routers in backend/app/api/routers/.
from backend.app.api.deps import get_session  # noqa: E402


def _split_csv(
    value: str | None,
) -> tuple[str, ...]:
    """Parse a comma-separated query parameter."""

    if not value:
        return ()

    return tuple(
        item.strip()
        for item in value.split(
            ","
        )
        if item.strip()
    )


# The two repeating sections forms ask for. Both share one table and
# one extension code path, because they share a shape.
HISTORY_KINDS = frozenset(
    {
        "work",
        "education",
    }
)


# Accepted values for the mark filter on /api/jobs.
MARK_FILTERS = frozenset(
    {
        "saved",
        "archived",
        "applied",
    }
)


class ApplicationDecision(BaseModel):
    """One confirmed row of an application import."""

    job_id: int

    applied_on: str | None = None

    status: str | None = None


class ExternalApplicationEntry(BaseModel):
    """One application with no stored posting to attach it to."""

    company: str

    title: str

    applied_on: str | None = None

    status: str | None = None

    url: str | None = None


class ApplicationImport(BaseModel):
    """The rows a user confirmed after reviewing the preview."""

    decisions: list[
        ApplicationDecision
    ] = []

    # Rows ACE could not place against a stored posting, kept as
    # standalone history rather than dropped.
    external: list[
        ExternalApplicationEntry
    ] = []


class AnswerItem(BaseModel):
    """One row of the answer bank."""

    label: str

    value: str = ""


class AnswerBank(BaseModel):
    """The whole answer bank, as submitted by the editor."""

    items: list[AnswerItem] = []


class ExtensionMemoryInput(BaseModel):
    concept: str = Field(min_length=3, max_length=180)
    question: str = Field(min_length=3, max_length=2000)
    answer: str = Field(min_length=1, max_length=10000)
    answer_type: str = Field(pattern="^(text|choice|yesno)$")
    source_host: str = Field(default="", max_length=255)
    expected_revision: int | None = None
    reuse_policy: str = Field(default="reusable", pattern="^(reusable|scoped|learned)$")


class HistoryItem(BaseModel):
    """One job or degree, as submitted by the editor."""

    employer: str = ""

    job_title: str = ""

    location: str = ""

    is_current: bool = False

    start_month: int | None = None

    start_year: int | None = None

    end_month: int | None = None

    end_year: int | None = None

    description: str = ""


class HistoryList(BaseModel):
    """A whole history, in the order the blocks should be filled."""

    items: list[HistoryItem] = []


class SourceRequest(BaseModel):
    """A company to start watching, as a URL or a name."""

    text: str = ""


class MarkUpdate(BaseModel):
    """A partial update to one job's marks.

    Every field is optional so a caller can toggle one mark without
    restating the others, which is what stops a save from wiping a
    review state.
    """

    saved: bool | None = None

    review_state: str | None = None

    clear_review: bool = False

    applied: bool | None = None

    application_status: str | None = None

    status_note: str | None = None


def _with_session_jobs(
    session: Session,
    *,
    runs: list[dict],
    per_session: int,
) -> list[dict]:
    """Attach each run's best few arrivals, for the feed.

    Done in one pass rather than a request per run: a feed showing
    twenty-five runs would otherwise cost twenty-five round trips to
    render three rows each.

    A run that found nothing keeps an empty list. That is deliberate:
    "21 found, none passed your filters" is the proof the system is
    working, and hiding those runs would make ACE look asleep during
    the many hours when it is running correctly and finding nothing.
    """

    if per_session <= 0:
        return runs

    resume = get_active_resume(
        session
    )

    # Three queries for the whole feed: which jobs lead each run, then
    # those jobs in one listing. It used to be a full listing per run,
    # about 140 queries for a page of 30 runs.
    picked = best_arrivals_by_run(
        session,
        run_ids=[
            run["id"]
            for run in runs
            if run.get("qualifying_discovered")
        ],
        per_run=per_session,
        resume_id=None if resume is None else resume.id,
    )

    wanted = [
        job_id
        for ids in picked.values()
        for job_id in ids
    ]

    by_id: dict[int, dict] = {}

    # In pages of the listing's maximum, so a long feed loses nothing.
    for start in range(0, len(wanted), MAX_PAGE_SIZE):
        chunk = tuple(wanted[start:start + MAX_PAGE_SIZE])
        page = list_jobs(
            session,
            filters=JobFilters(
                job_ids=chunk,
                resume_id=(
                    None
                    if resume is None
                    else resume.id
                ),
                sort="best_match",
                limit=len(chunk),
            ),
        )

        by_id.update(
            (job.id, _serialize_job(job))
            for job in page.items
        )

    enriched: list[dict] = [
        {
            **run,
            "jobs": [
                by_id[job_id]
                for job_id in picked.get(run["id"], [])
                if job_id in by_id
            ],
        }
        for run in runs
    ]

    return enriched


def _serialize_job(
    job,
) -> dict:
    """Render one job listing as JSON."""

    return {
        "id": job.id,
        "company": job.company,
        "title": job.title,
        "location": job.location,
        "official_url": (
            job.official_url
        ),
        "source": job.source,
        "source_account": (
            job.source_account
        ),
        "external_id": (
            job.external_id
        ),
        "requisition_id": (
            job.requisition_id
        ),
        "eligibility_status": (
            job.eligibility_status
        ),
        "role_family": (
            job.role_family
        ),
        "role_priority": (
            job.role_priority
        ),
        "reasons": list(
            job.reasons
        ),
        "required_experience_years": (
            job.required_experience_years
        ),
        "posted_at": (
            None
            if job.posted_at is None
            else job.posted_at.isoformat()
        ),
        "first_seen_at": (
            job.first_seen_at.isoformat()
        ),
        "last_seen_at": (
            job.last_seen_at.isoformat()
        ),
        "is_active": job.is_active,
        "closed_at": (
            None
            if job.closed_at is None
            else job.closed_at.isoformat()
        ),
        "posting_age_days": (
            job.posting_age_days
        ),
        "first_seen_session_id": (
            job.first_seen_session_id
        ),
        "is_early_career": (
            job.is_early_career
        ),
        "requirements_verified": (
            job.requirements_verified
        ),
        "match_score": job.match_score,
        # False until the active resume has scored this job, so a
        # missing score reads as "not scored yet", not "unreadable".
        "is_scored": job.is_scored,
        "match_state": job.match_state,
        "matched_skills": list(
            job.matched_skills
        ),
        "missing_skills": list(
            job.missing_skills
        ),
        "related_skills": list(
            job.related_skills
        ),
        "related_evidence": [
            {
                "skill": skill,
                "via": via,
            }
            for skill, via in (
                job.related_evidence
            )
        ],
        "previous_match_score": (
            job.previous_match_score
        ),
        "score_changed_at": (
            None
            if job.score_changed_at is None
            else job.score_changed_at.isoformat()
        ),
        "is_saved": job.is_saved,
        "review_state": (
            job.review_state
        ),
        "company_tier": (
            job.company_tier
        ),
        "application_status": (
            job.application_status
        ),
        "status_changed_at": (
            None
            if job.status_changed_at is None
            else job.status_changed_at.isoformat()
        ),
        "status_note": (
            job.status_note
        ),
        "applied_at": (
            None
            if job.applied_at is None
            else job.applied_at.isoformat()
        ),
        # A re-listing of a posting the user applied to, or null.
        "applied_before": (
            None
            if job.applied_before is None
            else {
                "job_id": job.applied_before.job_id,
                "title": job.applied_before.title,
                "location": (
                    job.applied_before.location
                ),
                "applied_at": (
                    job.applied_before
                    .applied_at.isoformat()
                ),
                "is_active": (
                    job.applied_before.is_active
                ),
                "requisition_id": (
                    job.applied_before
                    .requisition_id
                ),
                "count": job.applied_before.count,
                # Same company and requisition number: the opening the
                # user applied to, read from another board.
                "same_opening": (
                    job.applied_before.same_opening
                ),
            }
        ),
    }


def _sheet_date(
    moment: datetime | None,
) -> str:
    """Format a date the way the user's own tracker writes it.

    Their sheet carries no year, so the export does not add one. An
    export that reformats the columns it is meant to slot into is a
    file they have to fix before using.

    Rendered in the user's own zone, not UTC. Instants are stored in
    UTC, correctly, but "which day was this" is a question about where
    the person was standing. Formatting the UTC value directly reported
    an application marked at 19:43 on the 9th in Seattle as the 10th,
    because UTC had already rolled over -- so ACE's own screen and the
    sheet ACE exported disagreed about the same application.
    """

    if moment is None:
        return ""

    if (
        moment.tzinfo is None
        or moment.utcoffset()
        is None
    ):
        moment = moment.replace(
            tzinfo=timezone.utc
        )

    return moment.astimezone(
        ZoneInfo(
            get_settings()
            .display_timezone
        )
    ).strftime(
        "%-d %B"
    )


def _no_store(
    response,
):
    """Mark a response as never cacheable.

    Every route here reads rows the scheduler and the user are both
    changing. A browser reusing an earlier body shows a queue that no
    longer exists, and the reader cannot tell.
    """

    response.headers["Cache-Control"] = (
        "no-store, no-cache, must-revalidate"
    )

    return response


def create_app() -> FastAPI:
    """Build the ACE web application."""

    from backend.app.auth.guard import require_auth

    docs = get_settings().api_docs

    @asynccontextmanager
    async def lifespan(application):
        from backend.app.db.session import SessionLocal, engine
        from backend.app.scheduling.lasting_holds import join_gate
        # What the API reads from other sites (company logos) goes through
        # the same polite gate as the scheduler and keeps the same stops, so
        # no logo is asked for on a site that stopped ACE, Workday included.
        join_gate(SessionLocal)
        from backend.app.inbox.monitor import GmailMonitor
        from backend.app.api.routers.inbox import _settings_ready
        monitor = GmailMonitor(SessionLocal, engine) if get_settings().gmail_background_sync_enabled and _settings_ready() else None
        application.state.gmail_monitor = monitor
        if monitor:
            monitor.start()
        try:
            yield
        finally:
            if monitor:
                monitor.stop()

    # require_auth runs before every route, so a route added later is
    # private unless it is listed in guard.PUBLIC.
    app = FastAPI(
        title="ACE",
        description=(
            "Personal career-intelligence "
            "read model."
        ),
        version="1.0.0",
        lifespan=lifespan,
        dependencies=[
            Depends(
                require_auth
            )
        ],
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )

    # Coverage's employers that will not sponsor are counted over every
    # readable posting, about 659,000 of them, and change only as new
    # ones arrive. The page reads a snapshot at most ten minutes old,
    # refreshed in the background, instead of waiting for the count.
    from backend.app.db.session import SessionLocal

    app.state.sponsorship = Snapshot(
        sponsorship_refusals,
        max_age=600,
        sessions=SessionLocal,
    )

    @app.middleware("http")
    async def add_no_store(
        request,
        call_next,
    ):
        """Stop the browser caching a mutable read model."""

        response = await call_next(
            request
        )

        if request.scope["path"].startswith(
            "/api/"
        ):
            _no_store(
                response
            )

        # Basic hardening for every response. The pages are ace's own
        # and are never meant to be framed by another site.
        response.headers.setdefault(
            "X-Content-Type-Options", "nosniff"
        )
        response.headers.setdefault(
            "X-Frame-Options", "DENY"
        )
        response.headers.setdefault(
            "Referrer-Policy", "same-origin"
        )
        response.headers.setdefault(
            "Content-Security-Policy", "frame-ancestors 'none'"
        )

        return response

    @app.get(
        "/healthz"
    )
    def healthz(
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Report service and database health."""

        session.execute(
            text(
                "SELECT 1"
            )
        )

        return {
            "status": "ok",
            "checked_at": datetime.now(
                timezone.utc
            ).isoformat(),
        }

    @app.get(
        "/api/jobs"
    )
    def get_jobs(
        session: Session = Depends(
            get_session
        ),
        status: str | None = Query(
            default="PASS",
            description=(
                "Comma-separated "
                "eligibility statuses."
            ),
        ),
        family: str | None = Query(
            default=None,
            description=(
                "Comma-separated role "
                "families."
            ),
        ),
        priority: str | None = Query(
            default=None,
            description=(
                "Comma-separated role "
                "priorities."
            ),
        ),
        company: str | None = Query(
            default=None,
            description=(
                "Comma-separated company "
                "names."
            ),
        ),
        exclude_company: str | None = Query(
            default=None,
            description=(
                "Comma-separated company "
                "names to leave out. "
                "Combines with every other "
                "filter."
            ),
        ),
        source: str | None = Query(
            default=None,
            description=(
                "Comma-separated ATS "
                "providers."
            ),
        ),
        q: str | None = Query(
            default=None,
            description=(
                "Free-text search over "
                "title, company, location."
            ),
        ),
        max_age_days: int | None = Query(
            default=None,
            ge=1,
            le=3650,
            description=(
                "Only jobs posted within "
                "this many days."
            ),
        ),
        active_only: bool = Query(
            default=True,
        ),
        early_career_only: bool = Query(
            default=False,
            description=(
                "Only postings that "
                "explicitly present as "
                "new-grad roles."
            ),
        ),
        experience_fit_only: bool = Query(
            default=False,
            description=(
                "Only postings whose "
                "experience requirement "
                "is known to fit: "
                "labelled early career, "
                "or stating a ceiling "
                "the gate admitted."
            ),
        ),
        new_grad_only: bool = Query(
            default=False,
            description=(
                "Only postings whose "
                "title announces a "
                "new-graduate role."
            ),
        ),
        verified_only: bool = Query(
            default=False,
            description=(
                "Only postings whose "
                "requirements ACE could "
                "actually read."
            ),
        ),
        mark: str | None = Query(
            default=None,
            description=(
                "saved, archived or applied"
            ),
        ),
        session_id: int | None = Query(
            default=None,
            description=(
                "Only jobs first found in "
                "this discovery run."
            ),
        ),
        since: datetime | None = Query(
            default=None,
            description=(
                "Only jobs first seen after this "
                "instant, for new since last visit."
            ),
        ),
        max_detected_age_days: int | None = Query(
            default=None,
            ge=1,
            le=3650,
            description=(
                "Hide postings ACE detected more "
                "than this many days ago. Nothing "
                "is deleted; the row still exists."
            ),
        ),
        include_old: bool = Query(
            default=False,
            description=(
                "Also show openings that opened "
                "30 or more days ago, hidden by "
                "default. Nothing is deleted."
            ),
        ),
        tier: str | None = Query(
            default=None,
            description=(
                "Employer tiers to keep, comma "
                "separated: BIG_TECH, TOP_TIER, "
                "ESTABLISHED, OTHER."
            ),
        ),
        min_match: int | None = Query(
            default=None,
            ge=0,
            le=100,
            description=(
                "Hide postings scoring "
                "below this against the "
                "active resume."
            ),
        ),
        sort: str = Query(
            default="new_grad_first",
        ),
        limit: int = Query(
            default=DEFAULT_PAGE_SIZE,
            ge=1,
            le=MAX_PAGE_SIZE,
        ),
        offset: int = Query(
            default=0,
            ge=0,
        ),
        count_only: bool = Query(
            default=False,
            description=(
                "Only the total, for a "
                "badge; no page is read."
            ),
        ),
    ) -> dict:
        """Return one filtered page of jobs."""

        # Sorts combine, so this parses a comma-separated list rather
        # than validating one name. Unknown keys are dropped, not
        # rejected: a stale bookmark should still return the jobs.
        normalized_sort = (
            SORT_SEPARATOR.join(
                parse_sort(
                    sort
                )
            )
        )

        resume = get_active_resume(
            session
        )

        resume_id = (
            None
            if resume is None
            else resume.id
        )

        filters = JobFilters(
            statuses=_split_csv(
                status
            ),
            families=_split_csv(
                family
            ),
            priorities=_split_csv(
                priority
            ),
            companies=_split_csv(
                company
            ),
            exclude_companies=(
                _split_csv(
                    exclude_company
                )
            ),
            sources=_split_csv(
                source
            ),
            search=q,
            max_age_days=(
                max_age_days
            ),
            active_only=active_only,
            early_career_only=(
                early_career_only
            ),
            experience_fit_only=(
                experience_fit_only
            ),
            new_grad_only=(
                new_grad_only
            ),
            verified_only=verified_only,
            resume_id=resume_id,
            session_id=session_id,
            min_match=min_match,
            since=since,
            max_detected_age_days=(
                max_detected_age_days
            ),
            max_opening_age_days=(
                None
                if include_old
                else OLD_OPENING_DAYS
            ),
            tiers=_split_csv(
                tier
            ),
            mark=(
                mark
                if mark
                in MARK_FILTERS
                else None
            ),
            sort=normalized_sort,
            limit=limit,
            offset=offset,
        )

        if count_only:
            total = count_jobs(
                session,
                filters=filters,
            )

            return {
                "items": [],
                "total": total,
                "limit": 0,
                "offset": offset,
                "has_more": total > offset,
                "sort": normalized_sort,
                "resume_id": resume_id,
            }

        page = list_jobs(
            session,
            filters=filters,
        )

        return {
            "items": [
                _serialize_job(
                    job
                )
                for job in page.items
            ],
            "total": page.total,
            "limit": page.limit,
            "offset": page.offset,
            "has_more": page.has_more,
            "sort": normalized_sort,
            "resume_id": resume_id,
        }

    @app.get(
        "/api/jobs/{job_id}"
    )
    def get_one_job(
        job_id: int,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Return one job, so its page can be opened directly.

        Deliberately ignores the eligibility gate and the active filter:
        a link to a specific posting should resolve even after the
        posting closes or the rules change under it.
        """

        resume = get_active_resume(
            session
        )

        job = get_job(
            session,
            job_id=job_id,
            resume_id=(
                None
                if resume is None
                else resume.id
            ),
        )

        if job is None:
            raise HTTPException(
                status_code=404,
                detail="unknown job",
            )

        return _serialize_job(
            job
        )

    @app.get(
        "/api/stats"
    )
    def get_stats(
        session: Session = Depends(
            get_session
        ),
        family: str | None = Query(
            default=None,
        ),
        company: str | None = Query(
            default=None,
        ),
        exclude_company: str | None = Query(
            default=None,
        ),
        # Accepted so the headline count always describes the rows on
        # screen. A total that disagrees with the list reads as jobs
        # being withheld.
        tier: str | None = Query(
            default=None,
        ),
        source: str | None = Query(
            default=None,
        ),
        q: str | None = Query(
            default=None,
        ),
        max_age_days: int | None = Query(
            default=None,
            ge=1,
            le=3650,
        ),
        max_detected_age_days: int | None = Query(
            default=None,
            ge=1,
            le=3650,
        ),
        include_old: bool = Query(
            default=False,
            description=(
                "Also show openings that opened "
                "30 or more days ago, hidden by "
                "default. Nothing is deleted."
            ),
        ),
        active_only: bool = Query(
            default=True,
        ),
        early_career_only: bool = Query(
            default=False,
        ),
        experience_fit_only: bool = Query(
            default=False,
            description=(
                "Only postings whose "
                "experience requirement "
                "is known to fit: "
                "labelled early career, "
                "or stating a ceiling "
                "the gate admitted."
            ),
        ),
        new_grad_only: bool = Query(
            default=False,
            description=(
                "Only postings whose "
                "title announces a "
                "new-graduate role."
            ),
        ),
        verified_only: bool = Query(
            default=False,
        ),
    ) -> dict:
        """Return headline counts for the current filter selection.

        The same filters as /api/jobs are accepted so the headline total
        always equals the number of rows the user is looking at.
        """

        active_resume = (
            get_active_resume(
                session
            )
        )

        stats = build_stats(
            session,
            filters=JobFilters(
                resume_id=(
                    None
                    if active_resume is None
                    else active_resume.id
                ),
                families=_split_csv(
                    family
                ),
                companies=_split_csv(
                    company
                ),
                exclude_companies=(
                    _split_csv(
                        exclude_company
                    )
                ),
                tiers=_split_csv(
                    tier
                ),
                sources=_split_csv(
                    source
                ),
                search=q,
                max_age_days=(
                    max_age_days
                ),
                max_detected_age_days=(
                    max_detected_age_days
                ),
                max_opening_age_days=(
                    None
                    if include_old
                    else OLD_OPENING_DAYS
                ),
                active_only=active_only,
                early_career_only=(
                    early_career_only
                ),
                experience_fit_only=(
                    experience_fit_only
                ),
                new_grad_only=(
                    new_grad_only
                ),
                verified_only=verified_only,
            ),
        )

        last_poll = (
            last_poll_completed_at(
                session
            )
        )

        stats["last_poll_at"] = (
            None
            if last_poll is None
            else last_poll.isoformat()
        )

        return stats

    @app.get(
        "/api/sessions"
    )
    def get_sessions(
        session: Session = Depends(
            get_session
        ),
        limit: int = Query(
            default=20,
            ge=1,
            le=100,
        ),
        before: datetime | None = Query(
            default=None,
            description=(
                "Return runs started before "
                "this time, for paging "
                "further into history."
            ),
        ),
        jobs_per_session: int = Query(
            default=0,
            ge=0,
            le=10,
            description=(
                "Include this many top matches "
                "per run, for the feed."
            ),
        ),
    ) -> dict:
        """Return discovery runs and when ACE last checked.

        Runs exist only where something was actually found, so this is a
        history of arrivals rather than a log of scheduler activity.
        The last-checked time is separate, because a poll that found
        nothing is still a poll, and is only reported when ``before`` is
        unset: an older page is history, not a status check.
        """

        last_poll = (
            last_poll_completed_at(
                session
            )
            if before is None
            else None
        )

        return {
            "last_poll_at": (
                None
                if last_poll is None
                else last_poll.isoformat()
            ),
            "sessions": _with_session_jobs(
                session,
                runs=list_discovery_runs(
                    session,
                    limit=limit,
                    before=before,
                ),
                per_session=jobs_per_session,
            ),
        }

    @app.get(
        "/api/resume"
    )
    def get_resume(
        session: Session = Depends(
            get_session
        ),
        family: str | None = Query(
            default=None,
        ),
        min_match: int | None = Query(
            default=None,
            ge=0,
            le=100,
        ),
    ) -> dict:
        """Return the active resume and its skills gap."""

        resume = get_active_resume(
            session
        )

        if resume is None:
            return {
                "resume": None,
                "skills_gap": [],
            }

        return {
            "resume": {
                "id": resume.id,
                "label": resume.label,
                "filename": (
                    resume.filename
                ),
                "skills": list(
                    resume.extracted_skills
                    or []
                ),
                "uploaded_at": (
                    resume.uploaded_at
                    .isoformat()
                ),
            },
            "skills_gap": skills_gap(
                session,
                resume=resume,
                role_family=family,
                min_match=min_match,
            ),
        }

    @app.post(
        "/api/resume"
    )
    def upload_resume(
        file: UploadFile = File(
            ...
        ),
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Upload a resume and re-score the jobs a page can show.

        Scoring is keyword overlap over already-stored text rather than
        a model call, so the queue and marked jobs are re-ranked in this
        request instead of in a background job the user waits on.
        """

        payload = file.file.read(
            MAX_RESUME_BYTES + 1
        )

        if len(payload) > MAX_RESUME_BYTES:
            raise HTTPException(
                status_code=413,
                detail="A resume file is at most 5 MB.",
            )

        try:
            text = extract_resume_text(
                payload=payload,
                filename=(
                    file.filename or ""
                ),
            )

        except ResumeParseError as exc:
            raise HTTPException(
                status_code=400,
                detail=str(
                    exc
                ),
            ) from exc

        resume = store_resume(
            session,
            label=(
                file.filename or "resume"
            ),
            filename=(
                file.filename or "resume"
            ),
            raw_text=text,
        )

        scored = rescore_corpus(
            session,
            resume=resume,
        )

        session.commit()

        return {
            "resume_id": resume.id,
            "filename": resume.filename,
            "skills": list(
                resume.extracted_skills
                or []
            ),
            "jobs_scored": scored,
        }

    @app.get(
        "/api/applications/external"
    )
    def get_external_applications(
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Return applications with no stored posting behind them."""

        rows = list_external_applications(
            session
        )

        # When ACE first saw anything: these were sent before it, which
        # is why no posting is stored. Read here so the Applications
        # page needs no queue statistics to say so.
        corpus_started = session.scalar(
            select(
                func.min(
                    JobRecord.first_seen_at
                )
            )
        )

        return {
            "corpus_started_at": (
                None
                if corpus_started is None
                else (
                    corpus_started
                    if corpus_started.tzinfo
                    else corpus_started.replace(
                        tzinfo=timezone.utc
                    )
                ).isoformat()
            ),
            "items": [
                {
                    "id": row.id,
                    "company": row.company,
                    "title": row.title,
                    "applied_at": (
                        None
                        if row.applied_at is None
                        else row.applied_at
                        .isoformat()
                    ),
                    "application_status": (
                        row.application_status
                    ),
                    "url": row.url,
                }
                for row in rows
            ],
            "total": len(
                rows
            ),
        }

    @app.get(
        "/api/applications/export.csv"
    )
    def export_applications(
        session: Session = Depends(
            get_session
        ),
    ):
        """Return the whole application history as a spreadsheet.

        This is the direction the data should flow. Marking a job
        applied in ACE takes one click; retyping it into a sheet and
        uploading that sheet back is the same fact entered twice, and
        the second entry is the one that goes stale.

        Columns match the sheet the user already keeps, so the export
        drops straight into their existing tracker.
        """

        resume = get_active_resume(
            session
        )

        page = list_jobs(
            session,
            filters=JobFilters(
                mark="applied",
                statuses=(),
                active_only=False,
                resume_id=(
                    None
                    if resume is None
                    else resume.id
                ),
                sort="newest",
                limit=MAX_PAGE_SIZE,
            ),
        )

        # Paired with the date so the two sources can be merged into
        # one chronological sheet rather than one list after another.
        dated: list[
            tuple[
                datetime | None,
                list[str],
            ]
        ] = [
            (
                job.applied_at,
                [
                    job.company,
                    job.title,
                    "Full Time",
                    _sheet_date(
                        job.applied_at
                    ),
                    (
                        job.application_status
                        or "applied"
                    ).capitalize(),
                    job.official_url,
                ],
            )
            for job in page.items
        ]

        # History with no stored posting behind it belongs in the same
        # sheet: it is the same application either way.
        for record in (
            list_external_applications(
                session
            )
        ):
            dated.append(
                (
                    record.applied_at,
                    [
                        record.company,
                        record.title,
                        "Full Time",
                        _sheet_date(
                            record.applied_at
                        ),
                        (
                            record.application_status
                            or "applied"
                        ).capitalize(),
                        record.url or "",
                    ],
                )
            )

        # Oldest first, matching the order the user's own sheet is kept
        # in: they append each new application to the bottom. Exporting
        # newest-first handed them a file that was upside down relative
        # to the one it was meant to slot into.
        #
        # Undated history still sorts last rather than first, because an
        # application whose date was never recorded is the least useful
        # row to open a sheet with.
        dated.sort(
            key=lambda pair: (
                pair[0] is None,
                pair[0]
                or datetime.min,
            ),
        )

        buffer = io.StringIO()

        writer = csv.writer(
            buffer
        )

        writer.writerow(
            [
                "Company Name",
                "Role Title",
                "Type",
                "Date Applied",
                "Status",
                "Link",
            ]
        )

        writer.writerows(
            row
            for _, row in dated
        )

        return Response(
            content=buffer.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": (
                    "attachment; "
                    "filename=\"ace-applications.csv\""
                ),
            },
        )

    @app.get(
        "/api/answers"
    )
    def get_answers(
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Return the answer bank, in display order."""

        rows = session.scalars(
            select(
                ApplicationAnswerRecord
            ).order_by(
                ApplicationAnswerRecord
                .sort_order,
                ApplicationAnswerRecord.id,
            )
        ).all()

        return {
            "items": [
                {
                    "id": row.id,
                    "label": row.label,
                    "value": row.value,
                    # What kind of thing this is, so the editor can
                    # offer a toggle or a list rather than a text box,
                    # and the aliases for whatever is stored, so the
                    # extension can recognise the same concept under a
                    # form's own wording. Knowing that a job board and
                    # a job portal are the same thing is ACE's job, not
                    # something the user should have to type out.
                    **describe_answer(
                        row.label
                    ),
                    "aliases": list(
                        aliases_for(
                            row.label,
                            row.value,
                        )
                    ),
                }
                for row in rows
            ],
        }

    @app.get("/api/extension/memory")
    def get_extension_memory(session: Session = Depends(get_session)) -> dict:
        rows = session.scalars(select(ExtensionAnswerMemoryRecord).order_by(ExtensionAnswerMemoryRecord.id)).all()
        return {"items": [{
            "id": row.id, "concept": row.concept, "question": row.question,
            "answer": row.answer, "answer_type": row.answer_type,
            "reuse_policy": row.reuse_policy, "revision": row.revision,
            "source_host": row.source_host,
            "approved_at": row.approved_at.isoformat(),
            "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        } for row in rows]}

    @app.put("/api/extension/memory")
    def put_extension_memory(payload: ExtensionMemoryInput, session: Session = Depends(get_session)) -> dict:
        # The extension token may write only this narrow, idempotent resource.
        # Routine answers and reviewed scoped facts keep their original rules.
        # Learned answers are the owner's own answers from employer forms,
        # reused for questions with the same meaning (owner decision,
        # 2026-10-28); company motivation and signatures are never stored.
        question = payload.question.strip()
        from backend.app.answers.screening import valid_learned_memory, valid_screening_memory
        scoped = payload.reuse_policy == "scoped"
        learned = payload.reuse_policy == "learned"
        if not scoped and payload.concept.strip().startswith("fact:v1:"):
            raise HTTPException(status_code=422, detail="Screening facts require their scoped reuse policy.")
        if learned != payload.concept.strip().startswith("learn:"):
            raise HTTPException(status_code=422, detail="Learned answers use their own reuse policy and keys.")
        if learned and not valid_learned_memory(question, payload.concept.strip()):
            raise HTTPException(status_code=422, detail="Company motivation and signatures stay on the employer form.")
        if scoped and not valid_screening_memory(question, payload.concept.strip(), payload.answer,
                                                  payload.answer_type, payload.source_host):
            raise HTTPException(status_code=422, detail="This screening answer has no compatible reusable scope.")
        if not scoped and not learned and (re.search(
            r"\b(visa|sponsor(?:ship|ed|ing)?|work authori[sz]\w*|authorization to work|authorisation to work|authorized to work|authorised to work|right to work|citizen\w*|immigration|opt|cpt|practical training|f-?1|h-?1b|disability|veteran|ethnic\w*|race|gender|age|at least 18|18 years old|birth|criminal|felon|government|military|board of directors|export control|signature|certif\w*|attest\w*|privacy|consent\w*|acknowledg\w*|declar\w*|agree\w*|authoriz\w*|authoris\w*|salary|compensation|non.?compet\w*|non.?solicit\w*|signed|subject to any agreement|conflict of interest)\b",
            question, re.I,
        ) or re.search(r"\b(why do you want to|why are you interested in|what makes you want to join|ever worked|previously worked|formerly worked|been employed|currently employed|previously employed|employee of|employed at|employed with|worked at|worked for|temporary work for|interviewed for|search agency|employment agency|recruitment agency|contracted with|contractor at|contractor for|current contractor|current or former|applied to|applied for|recruiters?|agencies|referred by|our footprint|our 6.state footprint|this hybrid schedule|onsite at the office at least|family members|relatives|personal relationship|work at [a-z]|work for [a-z])\b", question, re.I)):
            raise HTTPException(status_code=422, detail="This question requires review on each application.")
        concept = payload.concept.strip()
        row = session.scalar(select(ExtensionAnswerMemoryRecord).where(ExtensionAnswerMemoryRecord.concept == concept))
        if row:
            if row.reuse_policy != payload.reuse_policy:
                raise HTTPException(status_code=409, detail="This memory has a different reuse policy. Keep its original record.")
            if payload.expected_revision is not None and payload.expected_revision != row.revision:
                raise HTTPException(status_code=409, detail="This answer changed. Refresh memory before editing.")
            if row.answer != payload.answer.strip() or row.question != question or row.answer_type != payload.answer_type:
                row.answer = payload.answer.strip()
                row.question = question
                row.answer_type = payload.answer_type
                row.source_host = payload.source_host
                row.revision += 1
                row.approved_at = datetime.now(timezone.utc)
        else:
            row = ExtensionAnswerMemoryRecord(
                concept=concept, question=question, answer=payload.answer.strip(),
                answer_type=payload.answer_type, source_host=payload.source_host, reuse_policy=payload.reuse_policy,
            )
            session.add(row)
        session.commit()
        session.refresh(row)
        return {"id": row.id, "revision": row.revision, "saved": True}

    @app.delete("/api/extension/memory/{memory_id}")
    def delete_extension_memory(memory_id: int, session: Session = Depends(get_session)) -> dict:
        row = session.get(ExtensionAnswerMemoryRecord, memory_id)
        if row:
            session.delete(row)
            session.commit()
        return {"deleted": bool(row)}

    @app.post("/api/extension/memory/{memory_id}/used")
    def mark_extension_memory_used(memory_id: int, session: Session = Depends(get_session)) -> dict:
        row = session.get(ExtensionAnswerMemoryRecord, memory_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Memory answer not found.")
        row.last_used_at = datetime.now(timezone.utc)
        session.commit()
        return {"recorded": True}

    @app.put(
        "/api/answers"
    )
    def put_answers(
        payload: AnswerBank,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Replace the answer bank with what the user submitted.

        A whole-bank replace rather than per-field patches, because the
        editor lets rows be added, renamed, reordered and removed in one
        pass and reconciling that field by field would be a worse API
        for no benefit at this size.
        """

        session.execute(
            delete(
                ApplicationAnswerRecord
            )
        )

        now = datetime.now(
            timezone.utc
        )

        kept = 0

        for index, item in enumerate(
            payload.items
        ):
            label = item.label.strip()

            if not label:
                continue

            session.add(
                ApplicationAnswerRecord(
                    label=label[:120],
                    value=item.value,
                    sort_order=index,
                    updated_at=now,
                )
            )

            kept += 1

        session.commit()

        return {
            "saved": kept,
        }

    @app.get(
        "/api/history/{kind}"
    )
    def get_history(
        kind: str,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Return the work or study history, most recent first."""

        if kind not in HISTORY_KINDS:
            raise HTTPException(
                status_code=404,
                detail=(
                    "History kind must be "
                    "work or education."
                ),
            )

        rows = session.scalars(
            select(
                HistoryEntryRecord
            ).where(
                HistoryEntryRecord.kind
                == kind
            ).order_by(
                HistoryEntryRecord
                .sort_order,
                HistoryEntryRecord.id,
            )
        ).all()

        return {
            "items": [
                {
                    "id": row.id,
                    "employer": row.employer,
                    "job_title": row.job_title,
                    "location": row.location,
                    "is_current": (
                        row.is_current
                    ),
                    "start_month": (
                        row.start_month
                    ),
                    "start_year": (
                        row.start_year
                    ),
                    "end_month": (
                        row.end_month
                    ),
                    "end_year": (
                        row.end_year
                    ),
                    "description": (
                        row.description
                    ),
                }
                for row in rows
            ],
        }

    @app.put(
        "/api/history/{kind}"
    )
    def put_history(
        kind: str,
        payload: HistoryList,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Replace one history with what the editor submitted.

        A whole-list replace, for the same reason the answer bank does
        it: the editor reorders and removes blocks in one pass, and
        reconciling that entry by entry would be a worse API for no
        benefit at this size.

        An entry naming neither an employer nor a title is dropped. A
        blank block is what an editor leaves behind when a row is added
        and not used, and storing it would put an empty block on the
        next form.
        """

        if kind not in HISTORY_KINDS:
            raise HTTPException(
                status_code=404,
                detail=(
                    "History kind must be "
                    "work or education."
                ),
            )

        session.execute(
            delete(
                HistoryEntryRecord
            ).where(
                HistoryEntryRecord.kind
                == kind
            )
        )

        written = 0

        for order, item in enumerate(
            payload.items
        ):
            if not (
                item.employer.strip()
                or item.job_title.strip()
            ):
                continue

            session.add(
                HistoryEntryRecord(
                    kind=kind,
                    sort_order=order,
                    employer=(
                        item.employer
                        .strip()
                    ),
                    job_title=(
                        item.job_title
                        .strip()
                    ),
                    location=(
                        item.location
                        .strip()
                    ),
                    is_current=(
                        item.is_current
                    ),
                    start_month=(
                        item.start_month
                    ),
                    start_year=(
                        item.start_year
                    ),
                    end_month=(
                        item.end_month
                    ),
                    end_year=(
                        item.end_year
                    ),
                    description=(
                        item.description
                        .strip()
                    ),
                )
            )

            written += 1

        session.commit()

        return {
            "saved": written,
        }

    @app.get(
        "/api/coverage"
    )
    def get_coverage(
        request: Request,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Report which target companies ACE cannot currently reach.

        The number that matters is the one nobody was being shown. A
        posting was found by hand at a company ACE had never heard of,
        and nothing anywhere said there were companies it could not
        see.
        """

        return coverage_report(
            session,
            sponsorship=request.app.state.sponsorship.get(
                session
            ),
        )

    @app.post(
        "/api/sources"
    )
    def post_source(
        payload: SourceRequest,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Start watching the company a URL or name refers to.

        Slow by the standards of this API -- it makes real requests to
        a third party -- and deliberately synchronous, because the
        answer is the whole point: the user wants to know whether the
        company is now covered, not that a job was queued.
        """

        text = payload.text.strip()

        if not text:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Give a careers URL, a job "
                    "link, or a company name."
                ),
            )

        result = add_source(
            session,
            text=text,
        )

        return {
            "status": result.status,
            "company": result.company,
            "source_type": (
                result.source_type
            ),
            "source_account": (
                result.source_account
            ),
            "job_count": (
                result.job_count
            ),
            "evidence": result.evidence,
            "detail": result.detail,
            "job": result.job,
            "linked": result.linked,
            "last_read_at": result.last_read_at,
            "next_check_at": result.next_check_at,
            "first_read_seconds": (
                result.first_read_seconds
            ),
        }

    @app.get(
        "/api/marks"
    )
    def get_marks(
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Return how many jobs carry each mark."""

        return mark_counts(
            session
        )

    @app.put(
        "/api/marks/{job_id}"
    )
    def put_mark(
        job_id: int,
        payload: MarkUpdate,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Set one job's marks.

        Absent fields are left alone, so saving a job never clears a
        review state recorded earlier.
        """

        if session.get(
            JobRecord,
            job_id,
        ) is None:
            raise HTTPException(
                status_code=404,
                detail="unknown job",
            )

        if (
            payload.review_state
            is not None
            and payload.review_state
            not in REVIEW_STATES
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "review_state must be "
                    "reviewed or dismissed"
                ),
            )

        if (
            payload.application_status
            is not None
            and payload.application_status
            not in APPLICATION_STATUSES
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "application_status must be "
                    "one of: "
                    + ", ".join(
                        APPLICATION_STATUSES
                    )
                ),
            )

        before = session.scalar(
        select(JobMarkRecord).where(JobMarkRecord.job_id == job_id)
    )
        before_status = before.application_status if before else None
        before_applied = before.applied_at if before else None
        record = set_mark(
            session,
            job_id=job_id,
            saved=payload.saved,
            review_state=(
                payload.review_state
            ),
            clear_review=(
                payload.clear_review
            ),
            applied=payload.applied,
            application_status=(
                payload.application_status
            ),
            status_note=(
                payload.status_note
            ),
        )

        if before_status != record.application_status or bool(before_applied) != bool(record.applied_at):
            from uuid import uuid4

            session.add(ApplicationEventRecord(
                application_key=f"job:{job_id}",
                kind={"interviewing": "interview", "screening": "recruiter_reply", "rejected": "rejection"}.get(record.application_status, record.application_status or "cleared"),
                previous_status=before_status,
                new_status=record.application_status,
                occurred_at=record.status_changed_at or record.applied_at,
                actor="owner",
                reason="Owner updated the application in ACE",
                dedupe_key=f"owner:{uuid4().hex}",
            ))

        session.commit()

        return {
            "job_id": record.job_id,
            "is_saved": record.is_saved,
            "review_state": (
                record.review_state
            ),
            "applied_at": (
                None
                if record.applied_at
                is None
                else record.applied_at
                .isoformat()
            ),
            "application_status": (
                record.application_status
            ),
            "status_changed_at": (
                None
                if record.status_changed_at
                is None
                else record.status_changed_at
                .isoformat()
            ),
            "status_note": (
                record.status_note
            ),
        }

    @app.post(
        "/api/applications/preview"
    )
    def preview_applications(
        file: UploadFile = File(
            ...,
        ),
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Report what importing this file would do, changing nothing.

        Separate from the import itself so a wrong match is seen before
        it is recorded, not after.
        """

        payload = file.file.read()

        try:
            rows = parse_applications(
                payload=payload,
                filename=(
                    file.filename or ""
                ),
            )
        except ApplicationParseError as error:
            raise HTTPException(
                status_code=422,
                detail=str(
                    error
                ),
            ) from error

        preview = preview_import(
            session,
            rows=rows,
        )

        by_number = {
            row.row_number: row
            for row in preview.rows
        }

        return {
            "counts": preview.counts,
            "total": len(
                preview.rows
            ),
            "rows": [
                {
                    "row_number": (
                        match.row_number
                    ),
                    "status": match.status,
                    "method": match.method,
                    "job_id": match.job_id,
                    "company": by_number[
                        match.row_number
                    ].company,
                    "title": by_number[
                        match.row_number
                    ].title,
                    "applied_on": (
                        None
                        if by_number[
                            match.row_number
                        ].applied_on
                        is None
                        else by_number[
                            match.row_number
                        ]
                        .applied_on
                        .isoformat()
                    ),
                    # Named apart from "status" above, which is the
                    # match outcome. One field cannot mean both how
                    # confidently ACE placed the row and where the
                    # application stands.
                    "application_status": (
                        by_number[
                            match.row_number
                        ].status
                    ),
                    "candidates": [
                        {
                            "job_id": (
                                candidate
                                .job_id
                            ),
                            "company": (
                                candidate
                                .company
                            ),
                            "title": (
                                candidate
                                .title
                            ),
                            # Without this the four Palantir options
                            # render identically and the choice cannot
                            # be made at all.
                            "location": (
                                candidate
                                .location
                            ),
                        }
                        for candidate
                        in match.candidates
                    ],
                }
                for match in preview.matches
            ],
        }

    @app.post(
        "/api/applications/import"
    )
    def import_applications(
        payload: ApplicationImport,
        session: Session = Depends(
            get_session
        ),
    ) -> dict:
        """Record applications for the confirmed rows only."""

        recorded = record_external_applications(
            session,
            entries=[
                {
                    "company": entry.company,
                    "title": entry.title,
                    "applied_on": (
                        entry.applied_on
                    ),
                    "status": (
                        entry.status
                        if entry.status
                        in APPLICATION_STATUSES
                        else None
                    ),
                    "url": entry.url,
                }
                for entry in payload.external
            ],
        )

        marked = apply_import(
            session,
            decisions=[
                {
                    "job_id": (
                        decision.job_id
                    ),
                    "applied_on": (
                        decision.applied_on
                    ),
                    "status": (
                        decision.status
                        if decision.status
                        in APPLICATION_STATUSES
                        else None
                    ),
                }
                for decision in (
                    payload.decisions
                )
            ],
        )

        session.commit()

        return {
            "marked": marked,
            "recorded": recorded,
        }

    @app.get(
        "/api/facets"
    )
    def get_facets(
        session: Session = Depends(
            get_session
        ),
        q: str | None = Query(
            default=None,
        ),
        company: str | None = Query(
            default=None,
        ),
        exclude_company: str | None = Query(
            default=None,
        ),
        source: str | None = Query(
            default=None,
        ),
        family: str | None = Query(
            default=None,
        ),
        tier: str | None = Query(
            default=None,
        ),
        early_career_only: bool = Query(
            default=False,
        ),
        experience_fit_only: bool = Query(
            default=False,
            description=(
                "Only postings whose "
                "experience requirement "
                "is known to fit: "
                "labelled early career, "
                "or stating a ceiling "
                "the gate admitted."
            ),
        ),
        new_grad_only: bool = Query(
            default=False,
            description=(
                "Only postings whose "
                "title announces a "
                "new-graduate role."
            ),
        ),
        verified_only: bool = Query(
            default=False,
        ),
        min_match: int | None = Query(
            default=None,
            ge=0,
            le=100,
        ),
        max_detected_age_days: (
            int | None
        ) = Query(
            default=None,
            ge=1,
            le=3650,
        ),
        include_old: bool = Query(
            default=False,
            description=(
                "Also show openings that opened "
                "30 or more days ago, hidden by "
                "default. Nothing is deleted."
            ),
        ),
        mark: str | None = Query(
            default=None,
        ),
    ) -> dict:
        """Return available filter options, counted where the user is.

        The same narrowing the Queue is under, so a count in the menu
        is the number of rows choosing it will actually show.
        """

        # min_match is scored against the active resume, so the filter
        # cannot be honoured without knowing which resume that is.
        resume = (
            None
            if min_match is None
            else get_active_resume(
                session
            )
        )

        return build_facets(
            session,
            filters=JobFilters(
                families=_split_csv(
                    family
                ),
                companies=_split_csv(
                    company
                ),
                exclude_companies=(
                    _split_csv(
                        exclude_company
                    )
                ),
                sources=_split_csv(
                    source
                ),
                tiers=_split_csv(
                    tier
                ),
                search=q,
                early_career_only=(
                    early_career_only
                ),
                experience_fit_only=(
                    experience_fit_only
                ),
                new_grad_only=(
                    new_grad_only
                ),
                verified_only=(
                    verified_only
                ),
                min_match=min_match,
                max_detected_age_days=(
                    max_detected_age_days
                ),
                max_opening_age_days=(
                    None
                    if include_old
                    else OLD_OPENING_DAYS
                ),
                mark=mark,
                resume_id=(
                    None
                    if resume is None
                    else resume.id
                ),
            ),
        )

    from backend.app.api.routers import (
        analytics,
        auth,
        bot,
        companies,
        coverage as coverage_routes,
        dashboard,
        export,
        inbox,
        pulls,
        studio,
        system,
    )

    for module in (
        analytics,
        auth,
        bot,
        companies,
        coverage_routes,
        dashboard,
        inbox,
        system,
        export,
        pulls,
        studio,
    ):
        app.include_router(
            module.router
        )

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        """Send people to the canonical Next.js application."""

        return RedirectResponse(
            get_settings().web_base_url.rstrip("/") + "/app/pulls",
            status_code=307,
        )

    return app


app = create_app()
