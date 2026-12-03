"""Discovery-run recording for ACE.

A person opening the web application wants to see "what arrived since I
last looked", grouped so it is scannable. A scheduler cycle is the wrong
unit for that: measured over 25 minutes, 38 of roughly 65 cycles polled
a single source, so cycle-level grouping would produce dozens of runs
holding one job each.

A session is therefore a *discovery run*. It opens when a cycle finds
new jobs and extends while further discoveries arrive close behind it,
which reproduces what someone means by "this morning's pull" without
inventing a fixed schedule the scheduler does not actually have.

Cycles that find nothing create no session, so the list stays
meaningful.

Claiming rather than threading
------------------------------

Jobs are attached to a session after the cycle, by claiming those first
seen inside its window. The alternative -- passing a session id down
through the scheduler, poll service, workflow, snapshot service and
repository -- would thread a presentation concern through five layers of
domain code to record something none of them care about.

This is safe because the scheduler is the only writer of new jobs, and
cycles do not overlap.
"""

from __future__ import annotations

from datetime import (
    datetime,
    timedelta,
    timezone,
)

from sqlalchemy import (
    func,
    select,
    update,
)
from sqlalchemy.orm import Session

from backend.app.db.models import (
    JobEvaluationRecord,
    JobRecord,
    PollSessionRecord,
)
from backend.app.persistence.openings import (
    OLD_OPENING_DAYS,
    opened_within,
)


# Discoveries arriving within this gap belong to the same run. Long
# enough to absorb a staggered sweep across 128 sources, short enough
# that a morning pull and an afternoon one stay separate.
# Activity is logged in fixed clock buckets rather than by merging on
# idleness. The scheduler completes a cycle every few seconds and polls
# whichever sources are due, so there is no natural "one pull" to log:
# a row per cycle is nine thousand a day, and merging on idleness
# produced one row covering two and a half hours that read as a single
# check at lunchtime.
#
# A bucket is a period the reader can reason about. Every fifteen
# minutes with any activity becomes exactly one row, always starting on
# the quarter hour, so the log is predictable and at most ninety-six
# rows a day.
SESSION_BUCKET = timedelta(
    minutes=15
)


SESSION_MERGE_WINDOW = SESSION_BUCKET


def bucket_start(
    moment: datetime,
) -> datetime:
    """Return the quarter-hour boundary a moment falls in."""

    return moment.replace(
        minute=(
            moment.minute
            // 15
        )
        * 15,
        second=0,
        microsecond=0,
    )


def _as_utc(
    value: datetime,
) -> datetime:
    """Normalize a stored timestamp to aware UTC."""

    if (
        value.tzinfo is None
        or value.utcoffset() is None
    ):
        return value.replace(
            tzinfo=timezone.utc
        )

    return value.astimezone(
        timezone.utc
    )


def unclaimed_job_ids(
    session: Session,
    *,
    since: datetime,
) -> list[int]:
    """Return jobs first seen since ``since`` that no run owns yet."""

    return list(
        session.scalars(
            select(
                JobRecord.id
            ).where(
                JobRecord.first_seen_session_id
                .is_(None),
                JobRecord.first_seen_at
                >= since,
            )
        ).all()
    )


def _open_session(
    session: Session,
    *,
    now: datetime,
    merge_window: timedelta,
) -> PollSessionRecord:
    """Return the run to extend, or start a new one."""

    recent = session.scalars(
        select(
            PollSessionRecord
        )
        .order_by(
            PollSessionRecord
            .last_activity_at.desc()
        )
        .limit(1)
    ).first()

    bucket = bucket_start(
        now
    )

    # Same bucket, same row. Compared on the boundary rather than on
    # elapsed idleness, so two checks either side of the quarter hour
    # are two rows however close together they ran.
    if recent is not None and bucket_start(
        _as_utc(
            recent.started_at
        )
    ) == bucket:
        return recent

    record = PollSessionRecord(
        started_at=bucket,
        last_activity_at=now,
        jobs_discovered=0,
        qualifying_discovered=0,
    )

    session.add(
        record
    )

    session.flush()

    return record


def record_check(
    session: Session,
    *,
    now: datetime | None = None,
    merge_window: timedelta = (
        SESSION_MERGE_WINDOW
    ),
) -> PollSessionRecord:
    """Record that ACE looked, whether or not it found anything.

    ``record_discoveries`` never creates an empty run, which is right
    for a run: a run is a group of jobs. But it left the activity log
    unable to answer the question it is read for. A check at 1:43pm
    that found nothing appeared nowhere, so the page showed its most
    recent entry as an hour old while the header said the last check
    was a minute ago, and the two read as a contradiction.

    The merge window does the work of keeping this affordable. The
    scheduler completes a cycle roughly every ten seconds, so a row per
    cycle would be nine thousand rows a day. Extending one row instead
    means a quiet stretch is a single entry whose span grows, and the
    log stays honest at around three rows an hour.
    """

    reference = (
        _as_utc(
            now
        )
        if now is not None
        else datetime.now(
            timezone.utc
        )
    )

    run = _open_session(
        session,
        now=reference,
        merge_window=merge_window,
    )

    run.last_activity_at = reference

    return run


def record_discoveries(
    session: Session,
    *,
    since: datetime,
    now: datetime | None = None,
    merge_window: timedelta = (
        SESSION_MERGE_WINDOW
    ),
) -> PollSessionRecord | None:
    """Attach jobs discovered since ``since`` to a discovery run.

    Returns:
        The run the jobs were attached to, or None when the cycle
        discovered nothing. A run is never created empty.
    """

    reference = (
        _as_utc(
            now
        )
        if now is not None
        else datetime.now(
            timezone.utc
        )
    )

    job_ids = unclaimed_job_ids(
        session,
        since=since,
    )

    if not job_ids:
        return None

    run = _open_session(
        session,
        now=reference,
        merge_window=merge_window,
    )

    session.execute(
        update(
            JobRecord
        )
        .where(
            JobRecord.id.in_(
                job_ids
            )
        )
        .values(
            first_seen_session_id=run.id
        )
    )

    # A month-old opening is not an arrival, even the first time ACE
    # sees it: the first read of a board brings in everything already
    # on it, and counted here it made the pull say "12 passed" and the
    # desktop alert fire for roles opened in June.
    qualifying = session.scalar(
        select(
            func.count()
        )
        .select_from(
            JobEvaluationRecord
        )
        .join(
            JobRecord,
            JobRecord.id
            == JobEvaluationRecord.job_id,
        )
        .where(
            JobEvaluationRecord.job_id.in_(
                job_ids
            ),
            JobEvaluationRecord
            .eligibility_status
            == "PASS",
            opened_within(
                OLD_OPENING_DAYS,
                now=reference,
            ),
        )
    )

    run.jobs_discovered = (
        run.jobs_discovered
        + len(job_ids)
    )

    run.qualifying_discovered = (
        run.qualifying_discovered
        + int(
            qualifying or 0
        )
    )

    run.last_activity_at = reference

    session.flush()

    return run


def record_attempts(
    run: PollSessionRecord,
    activity,
) -> None:
    """Store what a pull attempted, as well as what it read.

    ``activity`` is the scheduler's CheckActivity since the pull's
    start. Never lowered, like boards_checked: after a restart the
    scheduler remembers nothing from before it, and the pull already
    counted that. A null column becomes the first value seen.
    """

    for column, value in (
        (
            "sources_attempted",
            activity.sources_attempted,
        ),
        (
            "poll_attempts",
            activity.poll_attempts,
        ),
        # Boards that were reading fine and failed: a board gone for days, a
        # platform refusing ACE for days or one paused by its own hold is
        # known and listed on Coverage, so it does not make every pull
        # "Partial" (owner, 2026-12-02).
        (
            "failed_checks",
            activity.failed_new,
        ),
    ):
        setattr(
            run,
            column,
            max(
                getattr(run, column) or 0,
                int(value),
            ),
        )
