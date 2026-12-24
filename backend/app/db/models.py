"""Persistent SQLAlchemy models for ACE.

These classes represent durable database records rather than external
ATS payloads.

CanonicalJob is the normalized application-domain representation.
JobRecord is the durable PostgreSQL representation of a discovered job.
JobSourceRecord describes an external ATS account ACE should monitor.
JobEvaluationRecord materializes the deterministic eligibility decision
for one job so the web application can filter and sort in SQL instead of
re-running the gate over every stored job on every request.
"""

from datetime import (
    date,
    datetime,
)

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import (
    JSONB,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)
from sqlalchemy.types import JSON

from backend.app.db.base import Base
from backend.app.db.ownership import PrivateRow


# PostgreSQL should use BIGINT for durable identifiers.
#
# SQLite only provides implicit autoincrement semantics for a column whose
# declared type is exactly INTEGER PRIMARY KEY. The variant therefore keeps
# production PostgreSQL BIGINT behavior while allowing lightweight SQLite
# repository tests to exercise normal inserts without supplying fake IDs.
BIGINT_ID = BigInteger().with_variant(
    Integer(),
    "sqlite",
)


# PostgreSQL stores structured notification payloads as JSONB.
#
# SQLite has no JSONB type, so repository-level tests fall back to the
# generic JSON type while production keeps JSONB indexing behavior.
#
# none_as_null is required. Without it SQLAlchemy stores a Python None
# as the JSON value 'null' rather than SQL NULL, which would make
# "payload IS NULL" silently match nothing and hide rows that still need
# a structured payload.
JSON_PAYLOAD = JSONB(
    none_as_null=True
).with_variant(
    JSON(
        none_as_null=True
    ),
    "sqlite",
)


class JobRecord(Base):
    """Persistent representation of a job discovered by ACE."""

    __tablename__ = "jobs"

    __table_args__ = (
        UniqueConstraint(
            "source",
            "source_account",
            "external_id",
            name="uq_jobs_source_identity",
        ),
        Index(
            "ix_jobs_first_seen_at",
            "first_seen_at",
        ),
        Index(
            "ix_jobs_company",
            "company",
        ),
        Index(
            "ix_jobs_is_active",
            "is_active",
        ),
        Index(
            "ix_jobs_first_seen_session",
            "first_seen_session_id",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    source_account: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    # Workday uses the posting URL path as its identity, and those embed
    # the location and full title. One Target path reached 256
    # characters and failed a whole poll at the old 255 limit.
    external_id: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
    )

    company: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    requisition_id: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )

    title: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
    )

    # Eightfold lists every site a role is open in. Arcadis passed 500
    # characters and failed a whole poll at the old limit; cutting the
    # list instead could drop its only US site. See migration 0032.
    location: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    official_url: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    source_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Only a handful of providers expose this at all -- None means the
    # source never said, never "full-time assumed". Added after a real
    # Vestwell posting and a real T-Mobile posting both passed the
    # gate stating "contract" through Adzuna's own structured field,
    # which was being read and then dropped before it reached storage.
    employment_type: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    content_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
    )

    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # The discovery run that first saw this job, so the web application
    # can group new arrivals into readable batches instead of one long
    # undifferentiated list.
    first_seen_session_id: Mapped[int | None] = mapped_column(
        BIGINT_ID,
        ForeignKey(
            "poll_sessions.id",
            ondelete="SET NULL",
        ),
        nullable=True,
    )


class SourceState(Base):
    """Persistent state for one external ATS source account."""

    __tablename__ = "source_states"

    source: Mapped[str] = mapped_column(
        String(50),
        primary_key=True,
    )

    source_account: Mapped[str] = mapped_column(
        String(255),
        primary_key=True,
    )

    initialized_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    last_success_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    last_job_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    # HTTP validators from the last successful fetch. Sending these back
    # lets an unchanged board answer 304 with no body, skipping the
    # download, the parse and the diff entirely.
    http_etag: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    http_last_modified: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    last_unchanged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # When this source was last fetched unconditionally. A provider
    # returning a stale validator could otherwise keep answering 304
    # forever, and ACE would go quietly out of date.
    last_full_fetch_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class JobSourceRecord(Base):
    """Persistent external job source monitored by ACE.

    Company name is descriptive provenance metadata.

    Source identity is:

        source_type + source_account

    Company identity must never determine job eligibility.
    """

    __tablename__ = "job_sources"

    __table_args__ = (
        UniqueConstraint(
            "source_type",
            "source_account",
            name=(
                "uq_job_sources_"
                "source_identity"
            ),
        ),
        CheckConstraint(
            "poll_interval_seconds > 0",
            name=(
                "ck_job_sources_"
                "poll_interval_positive"
            ),
        ),
        Index(
            "ix_job_sources_enabled",
            "enabled",
            "source_type",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    source_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    source_account: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    source_host: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    company_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
    )

    poll_interval_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="300",
    )

    discovery_source: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    first_discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class JobEvaluationRecord(Base):
    """Materialized eligibility decision for one persisted job.

    Eligibility is a pure function of a job's normalized content, so the
    decision is cached rather than recomputed per request.

    ``content_hash`` records exactly which version of the job was
    evaluated, and ``rule_version`` records which gate produced it.
    Together they make a stale evaluation detectable instead of silently
    wrong after the job changes or the rules do.

    This table is derived data. It can be dropped and rebuilt from the
    jobs table at any time, which is why eligibility deliberately does
    not live on JobRecord itself.
    """

    __tablename__ = "job_evaluations"

    __table_args__ = (
        Index(
            (
                "ix_job_evaluations_"
                "status"
            ),
            "eligibility_status",
        ),
        Index(
            (
                "ix_job_evaluations_"
                "family_priority"
            ),
            "role_family",
            "role_priority",
        ),
        Index(
            (
                "ix_job_evaluations_"
                "early_career"
            ),
            "is_early_career",
        ),
        Index(
            (
                "ix_job_evaluations_"
                "new_grad"
            ),
            "is_new_grad",
        ),
        Index(
            (
                "ix_job_evaluations_"
                "verified"
            ),
            "requirements_verified",
        ),
    )

    job_id: Mapped[int] = mapped_column(
        BIGINT_ID,
        ForeignKey(
            "jobs.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
        autoincrement=False,
    )

    eligibility_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    role_family: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    role_priority: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    rule_version: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    reason_codes: Mapped[dict | None] = mapped_column(
        JSON_PAYLOAD,
        nullable=True,
    )

    reasons: Mapped[dict | None] = mapped_column(
        JSON_PAYLOAD,
        nullable=True,
    )

    required_experience_years: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    content_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    # True when the posting explicitly presents itself as a new-grad or
    # early-career role. Informational: it orders the queue, it never
    # excludes, because unlabelled roles are frequently open to grads.
    is_early_career: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )

    # True when the title itself announces a new-graduate role. A
    # narrower question than is_early_career, which also covers junior,
    # associate, entry level and "Engineer I", and asked separately
    # because the user asks it separately. Title only: a description
    # mentioning that new grads are welcome is a weaker claim than a
    # title announcing it, and this exists to be trusted without
    # reading the posting.
    is_new_grad: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )

    # False when the posting text was unavailable, so the rules reading
    # requirement text never ran. Such jobs stay in the web application
    # but are not emailed as ready to apply.
    requirements_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
    )

    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ResumeRecord(PrivateRow, Base):
    """One uploaded resume.

    Only one resume is active at a time. History is retained so a score
    change can be attributed to a resume edit rather than to a change in
    the job market.
    """

    __tablename__ = "resumes"

    __table_args__ = (
        Index(
            "ix_resumes_active",
            "is_active",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    label: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    filename: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    content_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    raw_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    extracted_skills: Mapped[dict | None] = mapped_column(
        JSON_PAYLOAD,
        nullable=True,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
    )

    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class JobResumeScoreRecord(PrivateRow, Base):
    """One posting scored against one resume.

    Derived data: it can be rebuilt from the resume and the job corpus,
    which is what makes re-scoring after a resume edit cheap.
    """

    __tablename__ = "job_resume_scores"

    __table_args__ = (
        Index(
            "ix_job_resume_scores_resume",
            "resume_id",
            "score",
        ),
    )

    job_id: Mapped[int] = mapped_column(
        BIGINT_ID,
        ForeignKey(
            "jobs.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
        autoincrement=False,
    )

    resume_id: Mapped[int] = mapped_column(
        BIGINT_ID,
        ForeignKey(
            "resumes.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
        autoincrement=False,
    )

    # Null when the posting carried too little signal to rank. An
    # unscored posting is not a badly-matching one.
    score: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    matched_skills: Mapped[dict | None] = mapped_column(
        JSON_PAYLOAD,
        nullable=True,
    )

    missing_skills: Mapped[dict | None] = mapped_column(
        JSON_PAYLOAD,
        nullable=True,
    )

    # Requirements earned at the partial rate, by way of a related skill
    # on the resume rather than the skill itself.
    related_skills: Mapped[dict | None] = mapped_column(
        JSON_PAYLOAD,
        nullable=True,
    )

    # What this posting scored before the last re-score. Null means it
    # has never been scored before, which is not the same as unchanged.
    previous_score: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    # Which scoring algorithm produced this row. Scores are derived data
    # with no other staleness signal, so without this a stored number
    # could reflect rules that no longer exist.
    algorithm_version: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
    )

    scored_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class PollSessionRecord(Base):
    """One discovery run: a batch of newly found jobs.

    Not one row per scheduler cycle. Most cycles poll a single source
    and find nothing, so cycle-level rows would be noise. A session is
    opened when a cycle discovers new jobs and extended while further
    discoveries arrive close behind it, which produces the grouping a
    person means by "this morning's pull".
    """

    __tablename__ = "poll_sessions"

    __table_args__ = (
        Index(
            "ix_poll_sessions_started",
            "started_at",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    jobs_discovered: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    qualifying_discovered: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    # How much the pull checked, as well as what was new in it. "31
    # postings seen" read as ACE having looked at 31 postings; in that
    # quarter hour it had read 483 boards holding about 63,000. Distinct
    # boards, so one polled three times in the window counts once; a
    # board that answered "unchanged" counts with its known size.
    boards_checked: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    postings_checked: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    # What the window attempted, recorded from migration 0040 on; null
    # on older rows, which the interface reports as not recorded.
    # sources_attempted: distinct boards with any finished attempt.
    # poll_attempts: every finished attempt, so one board polled three
    # times counts three. failed_checks: distinct boards with at least
    # one failed or refused attempt while they were reading fine (a good
    # read within a day; since 2026-12-02 boards already known to fail and
    # a platform's own pause are left out); a board that failed and then
    # succeeded in the same window is counted here and in
    # boards_checked, so the two may sum past sources_attempted.
    sources_attempted: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    poll_attempts: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    failed_checks: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    # When this pull's alert was sent. The guard against sending the
    # same pull twice, which matters because the scheduler decides what
    # to send on every cycle and a cycle runs every few seconds.
    #
    # A timestamp rather than a boolean so a silent failure is
    # distinguishable from a send that never happened.
    notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # What happened to that alert, because notified_at is set either way:
    # sent, failed (the provider refused or was unreachable), unconfigured
    # (no mail provider key, so nothing could leave), skipped (too old to
    # be useful, or nothing left to list). Null means never attempted.
    alert_status: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

class JobMarkRecord(PrivateRow, Base):
    """One person's standing judgement about one job.

    Unlike evaluations and scores, these cannot be recomputed. They are
    entered by hand, so they are authoritative rather than derived and
    must never be rebuilt or discarded by a re-score.
    """

    __tablename__ = "job_marks"

    __table_args__ = (
        CheckConstraint(
            "review_state IS NULL OR "
            "review_state IN "
            "('reviewed', 'dismissed')",
            name=(
                "ck_job_marks_"
                "review_state_valid"
            ),
        ),
        Index(
            "ix_job_marks_job_id",
            "job_id",
        ),
        Index(
            "ix_job_marks_saved",
            "is_saved",
        ),
        Index(
            "ix_job_marks_review_state",
            "review_state",
        ),
    )

    # Part of the key: two people may each mark the same job.
    user_id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=False,
    )

    job_id: Mapped[int] = mapped_column(
        BIGINT_ID,
        ForeignKey(
            "jobs.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
        autoincrement=False,
    )

    is_saved: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )

    # "reviewed" or "dismissed". One column rather than two booleans
    # because both mean "handled" and a job cannot be each at once.
    review_state: Mapped[str | None] = mapped_column(
        String(16),
        nullable=True,
    )

    applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Where the application stands now. Separate from applied_at, which
    # records when it was sent and never moves, because a rejection
    # must not overwrite the date it was applied.
    application_status: Mapped[str | None] = mapped_column(
        String(24),
        nullable=True,
    )

    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    status_note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ExternalApplicationRecord(PrivateRow, Base):
    """An application to a posting ACE never stored.

    ACE's corpus starts the day it began watching, so an application
    sent earlier, to a posting that has since closed, has nothing to
    attach to. These rows keep that history rather than discarding it,
    which is what stops the Applied page from being a record of what
    ACE happened to witness instead of where the user actually applied.

    They are never matched to a job. If ACE later discovers the same
    role reposted, that is a different opening.
    """

    __tablename__ = "external_applications"

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "match_key",
            name=(
                "uq_external_applications_"
                "match_key"
            ),
        ),
        Index(
            "ix_external_applications_status",
            "application_status",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    company: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    title: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
    )

    # Normalised company and title. Stored so the unique constraint can
    # enforce that re-importing a sheet updates rather than duplicates.
    match_key: Mapped[str] = mapped_column(
        String(600),
        nullable=False,
    )

    applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    application_status: Mapped[str | None] = mapped_column(
        String(24),
        nullable=True,
    )

    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    url: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ApplicationEventRecord(PrivateRow, Base):
    """Append-only evidence and corrections for an existing application."""

    __tablename__ = "application_events"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_key", name="uq_application_events_dedupe"),
        Index("ix_application_events_target", "application_key", "recorded_at"),
    )

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    application_key: Mapped[str] = mapped_column(String(80), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(24))
    new_status: Mapped[str | None] = mapped_column(String(24))
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    actor: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    gmail_message_id: Mapped[int | None] = mapped_column(BIGINT_ID, ForeignKey("gmail_messages.id"))
    undo_of_id: Mapped[int | None] = mapped_column(BIGINT_ID, ForeignKey("application_events.id"))
    dedupe_key: Mapped[str] = mapped_column(String(180), nullable=False)


class GmailConnectionRecord(Base):
    """Separate, opt-in Gmail grant; never shares the Google sign-in scope."""

    __tablename__ = "gmail_connections"
    __table_args__ = (UniqueConstraint("owner_id", name="uq_gmail_connections_owner"),)

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    encrypted_refresh_token: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    scope: Mapped[str] = mapped_column(String(255), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, server_default="paused")
    history_id: Mapped[str | None] = mapped_column(String(80))
    preview_baseline_history_id: Mapped[str | None] = mapped_column(String(80))
    preview_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(120))
    auto_outcomes_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GmailMessageRecord(PrivateRow, Base):
    """Minimum retained evidence; no raw email body or HTML is stored."""

    __tablename__ = "gmail_messages"
    __table_args__ = (
        UniqueConstraint("connection_id", "gmail_id", name="uq_gmail_messages_identity"),
        Index("ix_gmail_messages_review", "connection_id", "decision"),
    )

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    connection_id: Mapped[int] = mapped_column(BIGINT_ID, ForeignKey("gmail_connections.id"), nullable=False)
    gmail_id: Mapped[str] = mapped_column(String(128), nullable=False)
    thread_id: Mapped[str | None] = mapped_column(String(128))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sender: Mapped[str] = mapped_column(String(320), nullable=False)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    snippet: Mapped[str] = mapped_column(String(500), nullable=False)
    classification: Mapped[str] = mapped_column(String(40), nullable=False)
    requisition_id: Mapped[str | None] = mapped_column(String(120))
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    candidate_keys: Mapped[list | None] = mapped_column(JSON_PAYLOAD)
    decision_reason: Mapped[str] = mapped_column(String(300), nullable=False)
    selected_application_key: Mapped[str | None] = mapped_column(String(80))
    parser_version: Mapped[str] = mapped_column(String(24), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class CompanyPetitionReportRecord(Base):
    """Verified official legal-entity report, never a job probability."""

    __tablename__ = "company_petition_reports"
    __table_args__ = (
        UniqueConstraint("source_uri", "legal_entity", "period", "report_version", name="uq_company_petition_report"),
        Index("ix_company_petition_alias", "ace_company"),
    )

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    ace_company: Mapped[str] = mapped_column(String(255), nullable=False)
    legal_entity: Mapped[str] = mapped_column(String(255), nullable=False)
    source_name: Mapped[str] = mapped_column(String(120), nullable=False)
    source_uri: Mapped[str] = mapped_column(Text, nullable=False)
    metric_definition: Mapped[str] = mapped_column(String(200), nullable=False)
    period: Mapped[str] = mapped_column(String(60), nullable=False)
    report_version: Mapped[str] = mapped_column(String(80), nullable=False)
    petition_approvals: Mapped[int | None] = mapped_column(Integer)
    petition_denials: Mapped[int | None] = mapped_column(Integer)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    entity_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")


class ApplicationAnswerRecord(PrivateRow, Base):
    """One answer the user gives on most application forms.

    Label and value are free-form because no fixed schema survives
    contact with real forms: one asks for a portfolio, the next for a
    Dribbble, the next for "tell us something surprising".
    """

    __tablename__ = "application_answers"

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    label: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )

    value: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="",
    )

    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ExtensionAnswerMemoryRecord(PrivateRow, Base):
    """Owner-approved reusable answers, separate from the legacy answer bank."""

    __tablename__ = "extension_answer_memory"
    __table_args__ = (UniqueConstraint("user_id", "concept", name="uq_extension_answer_memory_concept"),)

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    concept: Mapped[str] = mapped_column(String(180), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    answer_type: Mapped[str] = mapped_column(String(24), nullable=False)
    reuse_policy: Mapped[str] = mapped_column(String(24), nullable=False, server_default="reusable")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    source_host: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HistoryEntryRecord(PrivateRow, Base):
    """One job or one degree, for the repeating blocks forms ask for.

    The answer bank cannot hold these. It is one value per question,
    and a work history is several of the same question over again:
    employer, title, dates and description, then a Remove link and
    another identical block underneath. Real Workday and Oracle forms
    ask for three or four.

    Work and study share a table because they share a shape. The
    columns are named for the job case and reused for the degree case
    (``employer`` holds the school, ``job_title`` the degree), which is
    a small dishonesty in the names bought in exchange for one set of
    date handling, one ordering rule and one extension code path. The
    alternative was two tables differing only in two column names.

    Dates are stored as a month and a year rather than a date. That is
    what the forms ask for -- two dropdowns, never a day -- and storing
    a real date would mean inventing a day that no form will ever show
    and no user ever typed.
    """

    __tablename__ = "history_entries"

    __table_args__ = (
        Index(
            "ix_history_entries_kind_order",
            "kind",
            "sort_order",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    # "work" or "education".
    kind: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    # Most recent first, which is the order every one of these forms
    # lists its blocks in.
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    employer: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        server_default="",
    )

    job_title: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        server_default="",
    )

    location: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        server_default="",
    )

    # Whether this is the role or course the user is still in. Forms
    # ask it as a Yes/No beside the dates, and answering it wrong is
    # what makes an end date required or forbidden.
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )

    start_month: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    start_year: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    end_month: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    end_year: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="",
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )



class SourceProbeRecord(Base):
    """The last attempt ACE made to find one company's job board.

    Coverage could say which companies ACE cannot reach and never why.
    That made the gap a wall rather than a queue: a hundred and
    fifty-four names with nothing to act on, no way to tell a company
    that had moved to an ATS ACE cannot read from one whose careers
    page had simply grown past a buffer size, and no way to notice
    that a name on the list had stopped being a company at all.

    Most of those turned out to be ACE's own failures, and they were
    found by hand, one at a time. This table exists so the next round
    does not have to be.

    One row per company, overwritten on each probe. The history of how
    a company was unreachable is not worth keeping; what it is
    unreachable *for*, today, is.
    """

    __tablename__ = "source_probes"

    __table_args__ = (
        UniqueConstraint(
            "company_key",
            name=(
                "uq_source_probes_company"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    # The normalised form, so a probe matches the company however the
    # list happens to spell it.
    company_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    company_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    # What happened, as one of a small set of outcomes the coverage
    # page groups by. Free text would be unreadable in aggregate and
    # an enum would need a migration every time a new ATS turns up.
    outcome: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )

    # The sentence a person reads. Says what is in the way, in the
    # terms they would use to fix it.
    detail: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="",
    )

    source_type: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    source_account: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class EmployerLead(Base):
    """One employer ACE has heard of, and what happened about it.

    A lead used to be a one-time result: a network's board with no US
    software role on the day it was read was dropped, and a company a
    probe could not reach kept that answer with nothing due to look
    again. Each row keeps where the lead came from, its state, why, and
    when ACE checks next. Evidence only: a row never registers a board.
    """

    __tablename__ = "employer_leads"

    __table_args__ = (
        UniqueConstraint(
            "company_key",
            name="uq_employer_leads_company_key",
        ),
        CheckConstraint(
            "state IN ('polling', 'waiting', 'checking', 'dormant', "
            "'noreader', 'refused', 'agency')",
            name="ck_employer_leads_state",
        ),
        Index(
            "ix_employer_leads_state",
            "state",
        ),
        Index(
            "ix_employer_leads_next_check_at",
            "next_check_at",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    # normalise_company(), the key source_probes already uses.
    company_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    company_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    # The strongest origin, for "Lead from". Every origin is in the list.
    origin: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
    )

    origin_details: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )

    state: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )

    # The sentence a person reads.
    reason: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="",
    )

    # Every board known for this employer, read or not: source_type,
    # source_account, source_host and, once read, what it held.
    boards: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    # None until something has actually looked.
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # When the owner pasted this in. Set for what they added themselves, so
    # "Added by you" lists only that, whatever else ACE also heard.
    owner_added_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    next_check_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    # Failed reads in a row, which stretch the wait before the next try.
    check_failures: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class HostPolicyRecord(Base):
    """What one host's robots.txt says about the pages ACE reads there.

    Dated and rechecked, so a host that starts refusing is noticed. The
    terms side is a person's dated reading, per platform, kept in
    coverage/host_terms.py because no program can judge it.
    """

    __tablename__ = "host_policies"

    __table_args__ = (
        CheckConstraint(
            "robots_verdict IN ('unknown', 'allowed', 'refused')",
            name="ck_host_policies_robots_verdict",
        ),
        Index(
            "ix_host_policies_next_check_at",
            "next_check_at",
        ),
    )

    host: Mapped[str] = mapped_column(
        String(255),
        primary_key=True,
    )

    platform: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )

    # 'unknown' until the file has been read once. A failed read keeps
    # an earlier verdict and is reported through last_error.
    robots_verdict: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default="unknown",
    )

    robots_detail: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="",
    )

    robots_status: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    # The paths the verdict was judged on: the ones ACE really reads.
    paths: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )

    last_error: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="",
    )

    # When the file was last read successfully.
    checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    next_check_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class EmployerPageReading(Base):
    """What one employer posting page said, when ACE last read it.

    Feed postings carry no description, so they are judged on the
    employer's own page. Kept per URL so a page is read once a week at
    most, and so the next feed poll does not restore the placeholder.
    """

    __tablename__ = "employer_page_readings"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    url: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        unique=True,
    )

    # read | no_description | disallowed | unreachable
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


# ----------------------------------------------------------------------
# Sign-in
# ----------------------------------------------------------------------
#
# ace has one private user, the owner. These tables exist so that the
# API refuses anyone else, not so that anyone can sign up: there is no
# open registration, and the owner is created from the command line.
#
# Every secret is stored as a SHA-256 hash (session and extension
# tokens, pairing codes, reset links) or an argon2id hash (the
# password). A database dump therefore holds nothing that signs in.


class UserRecord(Base):
    """A person who may sign in. Today only the owner."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    # Stored lowercased, compared lowercased.
    email: Mapped[str] = mapped_column(
        String(320),
        nullable=False,
        unique=True,
    )

    # The name shown throughout the workspace. Existing installations can
    # leave it blank until the owner saves My Account or signs in with a
    # provider that supplies a verified profile name.
    display_name: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        default="",
        server_default="",
    )

    first_name: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    last_name: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False, default="", server_default="")
    avatar_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    avatar_content_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    avatar_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    password_hash: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    # owner is the only role the API accepts. Anything else signs in and
    # is refused, so a second account can never read the owner's data
    # by accident before multi-user scoping exists.
    role: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="owner",
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    password_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    # Bound on the first successful owner-only Google OIDC sign-in.
    # Email is checked as well, but the provider subject is the stable
    # account identity and prevents a later email reassignment from
    # silently becoming the ACE owner.
    google_subject: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        unique=True,
    )


class AuthSessionRecord(Base):
    """One signed-in browser."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
    )

    # The CSRF token belongs to the session, so a token lifted from one
    # browser is worthless in another.
    csrf_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Shown in Settings so the owner can tell sessions apart. Trimmed,
    # never parsed.
    user_agent: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        default="",
    )


class ApiTokenRecord(Base):
    """A long-lived token for a device that cannot hold a cookie.

    The Chrome extension is the only one. It reads the answer bank and
    the work and education history and nothing else: the scope is
    checked on every request.
    """

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
    )

    # The first characters, kept in the clear so Settings can name a
    # token without being able to use it.
    prefix: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )

    scope: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class AuthCodeRecord(Base):
    """A one-time code for login, extension pairing, or password reset.

    Short-lived and single use. Only the hash is stored.
    """

    __tablename__ = "auth_codes"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    code_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
    )

    # pairing | login_verification | password_reset
    purpose: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    target_email: Mapped[str | None] = mapped_column(String(320), nullable=True)

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class LoginAttemptRecord(Base):
    """One sign-in or pairing attempt, kept to slow down guessing.

    Stored rather than held in memory so a restart does not reset the
    count, and so two API processes agree on it.
    """

    __tablename__ = "login_attempts"

    __table_args__ = (
        Index(
            "ix_login_attempts_key_at",
            "key",
            "attempted_at",
        ),
    )

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    # "email:<address>", "ip:<address>" or "pair:<address>".
    key: Mapped[str] = mapped_column(
        String(400),
        nullable=False,
    )

    succeeded: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )

    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )



# ----------------------------------------------------------------------
# Resume Studio
# ----------------------------------------------------------------------
#
# Facts are kept apart from wording. A career fact is something the
# owner has said is true (or ace suggested and the owner has not yet
# confirmed); a resume version is wording built on top of facts. The
# original files are kept untouched so every extraction can be checked
# against its source.


class ResumeDocumentRecord(PrivateRow, Base):
    """An uploaded resume or template file, kept exactly as uploaded."""

    __tablename__ = "resume_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # resume | template
    kind: Mapped[str] = mapped_column(String(16), nullable=False)

    filename: Mapped[str] = mapped_column(String(255), nullable=False)

    media_type: Mapped[str] = mapped_column(String(120), nullable=False)

    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)

    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    extracted_text: Mapped[str] = mapped_column(Text, nullable=False)

    # pdfplumber | python-docx | text
    parser: Mapped[str] = mapped_column(String(24), nullable=False)

    # Layout findings: pages, tables, columns, headings and styles.
    report: Mapped[dict | None] = mapped_column(JSON_PAYLOAD, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CareerFactRecord(PrivateRow, Base):
    """One thing about the owner's career, with where it came from."""

    __tablename__ = "career_facts"

    __table_args__ = (
        Index("ix_career_facts_kind_status", "kind", "status"),
        CheckConstraint(
            "status IN ('verified', 'suggested', 'deprecated', 'needs_clarification')",
            name="ck_career_facts_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # experience | education | project | skill | certification | summary | preference
    kind: Mapped[str] = mapped_column(String(24), nullable=False)

    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    organization: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    # "2022-01"; end may also be "present".
    start_date: Mapped[str] = mapped_column(String(10), nullable=False, default="")

    end_date: Mapped[str] = mapped_column(String(10), nullable=False, default="")

    bullets: Mapped[list | None] = mapped_column(JSON_PAYLOAD, nullable=True)

    skills: Mapped[list | None] = mapped_column(JSON_PAYLOAD, nullable=True)

    # The source lines, verbatim, for a parsed fact.
    evidence: Mapped[str] = mapped_column(Text, nullable=False, default="")

    status: Mapped[str] = mapped_column(String(24), nullable=False)

    # parsed | user
    origin: Mapped[str] = mapped_column(String(16), nullable=False)

    source_document_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_documents.id", ondelete="SET NULL"), nullable=True
    )

    note: Mapped[str] = mapped_column(Text, nullable=False, default="")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CareerFactEventRecord(PrivateRow, Base):
    """The audit trail: every change to a fact, by whom and from what."""

    __tablename__ = "career_fact_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    fact_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("career_facts.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # created | edited | status
    action: Mapped[str] = mapped_column(String(16), nullable=False)

    from_status: Mapped[str] = mapped_column(String(24), nullable=False, default="")

    to_status: Mapped[str] = mapped_column(String(24), nullable=False, default="")

    # The fields before the change, so an edit can be read back.
    before: Mapped[dict | None] = mapped_column(JSON_PAYLOAD, nullable=True)

    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ResumeVersionRecord(PrivateRow, Base):
    """A resume's wording: the master, or a version tailored to a job."""

    __tablename__ = "resume_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    label: Mapped[str] = mapped_column(String(255), nullable=False)

    # master | tailored
    kind: Mapped[str] = mapped_column(String(16), nullable=False)

    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_versions.id", ondelete="SET NULL"), nullable=True
    )

    document_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_documents.id", ondelete="SET NULL"), nullable=True
    )

    template_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_documents.id", ondelete="SET NULL"), nullable=True
    )

    job_id: Mapped[int | None] = mapped_column(
        BIGINT_ID, ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )

    body_text: Mapped[str] = mapped_column(Text, nullable=False)

    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    # draft | approved | archived
    status: Mapped[str] = mapped_column(String(16), nullable=False)

    # The version the job list scores against.
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ResumeAssessmentRecord(PrivateRow, Base):
    """One run of the checker, kept so versions can be compared over time."""

    __tablename__ = "resume_assessments"

    __table_args__ = (
        Index("ix_resume_assessments_version", "version_id", "created_at"),
        Index("ix_resume_assessments_job", "job_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("resume_versions.id", ondelete="CASCADE"), nullable=False
    )

    job_id: Mapped[int | None] = mapped_column(
        BIGINT_ID, ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )

    # stored | pasted
    job_source: Mapped[str] = mapped_column(String(16), nullable=False)

    job_title: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    job_company: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    job_text_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    # Kept for a pasted job, which has no other home.
    job_text: Mapped[str] = mapped_column(Text, nullable=False, default="")

    algorithm_version: Mapped[str] = mapped_column(String(40), nullable=False)

    # scored | insufficient_job_data | unreadable_resume
    state: Mapped[str] = mapped_column(String(32), nullable=False)

    aggregate: Mapped[int | None] = mapped_column(Integer, nullable=True)

    confidence: Mapped[str] = mapped_column(String(8), nullable=False)

    result: Mapped[dict] = mapped_column(JSON_PAYLOAD, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RecallRunRecord(Base):
    """One day's score against the test lists (REC-01).

    Derived and rebuildable: the scheduler reads the two test lists once a
    Pacific day and records how many of their open roles ACE holds from the
    employer's board, only as a feed copy, or not at all, with the missed
    roles and why. Nothing else writes it, and nothing reads it to find jobs.
    """

    __tablename__ = "recall_runs"

    __table_args__ = (
        UniqueConstraint(
            "day",
            name="uq_recall_runs_day",
        ),
    )

    id: Mapped[int] = mapped_column(
        BIGINT_ID,
        primary_key=True,
        autoincrement=True,
    )

    # The Pacific day the score is for.
    day: Mapped[date] = mapped_column(Date, nullable=False)

    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    # Totals, each list's counts and the leak check.
    summary: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    # The missed roles, each with what ACE knows about the company.
    missed: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
