"""Notice a board that stopped answering, and find where its company went.

A company that moves its jobs to another ATS leaves its old board
answering 404, or answering with nothing. The scheduler logged each
failure and carried on, and nothing else looked: Postman's Greenhouse
board had been gone seventeen days, and Amplitude, Wayve and Iterable
had all moved to Ashby, before anyone noticed. Their new postings were
never read, and their old ones stayed "active" -- so the Coverage page
went on counting all four as reached.

A source is dark once it has gone a day without a successful poll (or
three of its own intervals, for the slow ones). Each dark source's
company is diagnosed again, exactly as the coverage probe does it. If
the company is now on a different board, that board is registered and
the dead one retired, its leftover postings closed so they cannot sit
beside the live copies. If nothing better is found the source is left
alone -- a board answering nothing may be a company with no openings --
and it is listed as dark, which is the part that was missing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import (
    datetime,
    timedelta,
    timezone,
)

import sqlalchemy as sa
from sqlalchemy.orm import Session

from backend.app.coverage.host_policy import newly_refused, refused_hosts
from backend.app.coverage.companies import (
    SOURCE_HOSTS,
    registration_interval,
)
from backend.app.coverage.diagnosis import (
    Diagnosis,
    diagnose,
)
from backend.app.db.models import (
    JobSourceRecord,
    SourceState,
)
from backend.app.discovery.feed_links import (
    existing_board,
)
from backend.app.persistence.repository import (
    JobRepository,
)


DARK_AFTER = timedelta(
    hours=24,
)


# A daily source a few hours late is not dark.
DARK_AFTER_INTERVALS = 3

# Platforms that limit how fast ACE may read them (Workday paces and refuses
# ACE's address; Workable refuses it). A board there that has not answered
# for a day is usually the platform's refusal, not a move, and a Workday
# tenant's other career site is another board (DIS-03), not a new address.
# On 2026-11-18, with Workday refusing ACE, this check took nearly five
# hours waiting on Workday's pace and retired eight Workday boards (Visa's
# early careers site among them) for other sites, closing their postings.
# Boards there stay dark and listed; they are never moved by this check.
NOT_MOVED_ON = frozenset({"workday", "workable"})


@dataclass(
    frozen=True,
    slots=True,
)
class DarkSource:
    """An enabled source with no successful poll for too long."""

    source_type: str

    source_account: str

    company_name: str

    # None when it has never once succeeded.
    last_success_at: datetime | None

    dark_since: datetime

    # Where the board is read, for the robots check.
    source_host: str | None = None


@dataclass(
    frozen=True,
    slots=True,
)
class Recovery:
    """What one dark source's diagnosis turned up, and what was done."""

    dark: DarkSource

    diagnosis: Diagnosis

    # The board registered in its place, when the company had moved.
    replaced_by: tuple[str, str] | None

    closed_jobs: int


def _as_utc(
    moment: datetime,
) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(
            tzinfo=timezone.utc,
        )

    return moment


def dark_sources(
    session: Session,
    *,
    now: datetime | None = None,
) -> list[DarkSource]:
    """Enabled sources that have gone too long without answering.

    A source that has never succeeded is counted from when it was
    added, so a board registered an hour ago is not dark yet.
    """

    moment = now or datetime.now(
        timezone.utc,
    )

    rows = session.execute(
        sa.select(
            JobSourceRecord,
            SourceState.last_success_at,
        )
        .outerjoin(
            SourceState,
            sa.and_(
                SourceState.source
                == JobSourceRecord.source_type,
                SourceState.source_account
                == JobSourceRecord.source_account,
            ),
        )
        .where(
            JobSourceRecord.enabled.is_(True),
        )
        .order_by(
            JobSourceRecord.company_name,
        )
    ).all()

    dark: list[DarkSource] = []

    for record, last_success_at in rows:
        since = _as_utc(
            last_success_at
            or record.created_at
        )

        allowed = max(
            DARK_AFTER,
            timedelta(
                seconds=(
                    record.poll_interval_seconds
                    * DARK_AFTER_INTERVALS
                ),
            ),
        )

        if moment - since < allowed:
            continue

        dark.append(
            DarkSource(
                source_type=record.source_type,
                source_account=record.source_account,
                company_name=record.company_name,
                last_success_at=(
                    _as_utc(
                        last_success_at
                    )
                    if last_success_at
                    else None
                ),
                dark_since=since,
                source_host=record.source_host,
            )
        )

    return dark


def _same_board(
    dark: DarkSource,
    source_type: str,
    source_account: str,
) -> bool:
    # Accounts differ in case between lists ("Lightfield" and
    # "lightfield"); the providers do not care, so neither does this.
    return (
        dark.source_type == source_type
        and dark.source_account.lower()
        == source_account.lower()
    )


def recover_dark_sources(
    session: Session,
    *,
    now: datetime | None = None,
    diagnose: Callable[
        [str],
        Diagnosis,
    ] = diagnose,
) -> list[Recovery]:
    """Diagnose every dark source again, and follow any that moved.

    The caller owns the transaction. Nothing here fetches more than the
    coverage probe would for the same company.
    """

    moment = now or datetime.now(
        timezone.utc,
    )

    recoveries: list[Recovery] = []

    refused = refused_hosts(
        session,
    )

    for dark in dark_sources(
        session,
        now=moment,
    ):
        if dark.source_type in NOT_MOVED_ON:
            continue
        # A board whose host's robots.txt refuses ACE is silent because ACE
        # no longer asks it (backend/app/polite.py, 2026-12-15), not because
        # it moved: it stays listed as refused and is never replaced.
        if newly_refused(
            session,
            dark.source_type,
            dark.source_account,
            dark.source_host,
            refused=refused,
        ):
            continue

        diagnosis = diagnose(
            dark.company_name
        )

        candidate = diagnosis.candidate

        # A board on a host whose robots rules refuse ACE is never newly
        # read, whatever moved: SmartRecruiters' postings service has
        # refused since 2026-11-05, yet five SmartRecruiters boards were
        # added this way on 2026-11-17 (Chat 7).
        if candidate is not None and newly_refused(
            session,
            candidate.source_type,
            candidate.source_account,
            candidate.source_host,
        ):
            candidate = None

        if candidate is None or _same_board(
            dark,
            candidate.source_type,
            candidate.source_account,
        ):
            recoveries.append(
                Recovery(
                    dark=dark,
                    diagnosis=diagnosis,
                    replaced_by=None,
                    closed_jobs=0,
                )
            )

            continue

        retired = session.scalar(
            sa.select(
                JobSourceRecord,
            ).where(
                JobSourceRecord.source_type
                == dark.source_type,
                JobSourceRecord.source_account
                == dark.source_account,
            )
        )

        replacement = existing_board(
            session,
            candidate.source_type,
            candidate.source_account,
        )

        if replacement is None:
            session.add(
                JobSourceRecord(
                    source_type=(
                        candidate.source_type
                    ),
                    source_account=(
                        candidate.source_account
                    ),
                    # The name the user already knows this company by,
                    # not whatever the new board calls itself.
                    company_name=(
                        dark.company_name
                    ),
                    source_host=(
                        candidate.source_host
                        or SOURCE_HOSTS.get(
                            candidate.source_type
                        )
                    ),
                    enabled=True,
                    # The old board's cadence, unless the new board's
                    # provider asks for less: a company that moved to
                    # Eightfold is polled as Eightfold boards are.
                    poll_interval_seconds=max(
                        retired.poll_interval_seconds,
                        registration_interval(
                            candidate.source_type
                        ),
                    ),
                    discovery_source=(
                        "dark_source_recovery"
                    ),
                    last_verified_at=moment,
                )
            )

        elif not replacement.enabled:
            replacement.enabled = True

        retired.enabled = False

        # Its postings now arrive from the new board. Left open, each
        # would sit in the queue beside its live copy, pointing at a
        # page that no longer exists.
        closed = JobRepository(
            session,
        ).mark_missing_jobs_inactive(
            source=dark.source_type,
            source_account=dark.source_account,
            observed_external_ids=[],
            observed_at=moment,
        )

        recoveries.append(
            Recovery(
                dark=dark,
                diagnosis=diagnosis,
                replaced_by=(
                    candidate.source_type,
                    candidate.source_account,
                ),
                closed_jobs=closed,
            )
        )

    session.flush()

    return recoveries
