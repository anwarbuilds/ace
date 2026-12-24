"""Poll a board as often as what it has produced deserves.

Boards found in bulk -- trackers, the corpus, the long tail of discovery
-- were registered daily, because polling thousands of boards every few
minutes is neither possible nor polite. That was right for a board that
had never produced anything. It stayed the rule after a board started
producing exactly the roles the user wants: an audit on 2026-10-04
found 59 daily boards that had produced passing roles, among them
Amazon, Clera (73), Nuro, Neuralink, Twitch, Discord, Plaid, Replit,
IMC and Jump Trading. A role opened at any of them could wait a day.

A board that has ever produced a role passing the gate is polled at its
provider's registration cadence -- fifteen minutes, or an hour for
Eightfold -- from then on. So is every board on a provider that returns
a whole board in one request (Greenhouse, Ashby, Lever,
SmartRecruiters), productive or not: there a fifteen-minute poll costs
four requests an hour, and waiting for a first passing role meant that
first role waited a day. Duolingo's reached the feed a day before ACE
read it on Duolingo's own board.

Boards registered in bulk from startup talent networks were once the
exception, hourly until they produced a passing role, because several
hundred of them at fifteen minutes would have added a third to the
scheduler's work. After fair turns and the write fixes of 2026-11-10 the
same cheap reads cost about a third of one worker, and the owner asked for
everything to reach them as fast as possible, so they are read every
fifteen minutes too.

Promotion only: a board is never slowed down here, so a cadence someone
set by hand -- Starbucks and Arcadis on Eightfold, every six hours -- is
never undone.

One exception, for being polite (2026-12-15). Cloudflare declined to list
ACE as a verified bot, naming its request rates; ACE now sends at most one
request a second to one site (backend/app/polite.py), and Ashby alone was
planned at 6,644 requests an hour. A board on a one-request provider that
ACE found by itself -- a probe, a feed's link, the lead check, a talent
network, the dark-board check -- and that has never produced a role passing
the gate is read hourly, and is promoted back to fifteen minutes the first
time it produces one. The owner's own picks (the curated list, boards added
by hand, missed test-list roles, the new-grad trackers) keep their cadence.
Only a board at the automatic fifteen minutes is slowed, never one whose
cadence someone set.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from backend.app.coverage.companies import (
    CURATED_POLL_INTERVAL_SECONDS,
    MULTI_EMPLOYER_SOURCES,
    SINGLE_REQUEST_PROVIDERS,
    productive_interval,
    registration_interval,
)
from backend.app.db.models import (
    JobEvaluationRecord,
    JobRecord,
    JobSourceRecord,
)


# How often a board ACE found by itself is read until it produces a passing role.
UNPRODUCTIVE_POLL_INTERVAL_SECONDS = 3600

# Where such boards came from (job_sources.discovery_source, exactly).
FOUND_AUTOMATICALLY = frozenset(
    {
        "board_probe",
        "feed_link",
        "lead_ledger",
        "talent_network",
        "dark_source_recovery",
    }
)


def found_automatically(
    discovery_source: str | None,
) -> bool:
    """Whether a board came from ACE's own discovery, not the owner's picks."""

    return (discovery_source or "") in FOUND_AUTOMATICALLY


@dataclass(
    frozen=True,
    slots=True,
)
class Promotion:
    """One board moved to a faster cadence."""

    source_type: str

    source_account: str

    company_name: str

    old_interval: int

    new_interval: int

    passing_roles: int


def promote_productive_sources(
    session: Session,
) -> list[Promotion]:
    """Speed up every slow board that has produced a passing role.

    The caller owns the transaction.
    """

    productive = (
        sa.select(
            JobRecord.source,
            JobRecord.source_account,
            sa.func.count().label("passing"),
        )
        .join(
            JobEvaluationRecord,
            JobEvaluationRecord.job_id == JobRecord.id,
        )
        .where(
            JobEvaluationRecord.eligibility_status == "PASS",
        )
        .group_by(
            JobRecord.source,
            JobRecord.source_account,
        )
        .subquery()
    )

    rows = session.execute(
        sa.select(
            JobSourceRecord,
            productive.c.passing,
        )
        .outerjoin(
            productive,
            sa.and_(
                productive.c.source
                == JobSourceRecord.source_type,
                productive.c.source_account
                == JobSourceRecord.source_account,
            ),
        )
        .where(
            JobSourceRecord.enabled.is_(True),
            # A feed carries many employers; its cadence is its own.
            JobSourceRecord.source_type.notin_(
                sorted(MULTI_EMPLOYER_SOURCES)
            ),
        )
    ).all()

    promotions: list[Promotion] = []

    for record, passing in rows:
        if passing:
            target = productive_interval(
                record.source_type
            )

        elif (
            record.source_type
            in SINGLE_REQUEST_PROVIDERS
        ):
            target = (
                UNPRODUCTIVE_POLL_INTERVAL_SECONDS
                if found_automatically(record.discovery_source)
                else registration_interval(
                    record.source_type
                )
            )

        else:
            continue

        if record.poll_interval_seconds <= target:
            continue

        promotions.append(
            Promotion(
                source_type=record.source_type,
                source_account=record.source_account,
                company_name=record.company_name,
                old_interval=record.poll_interval_seconds,
                new_interval=target,
                passing_roles=int(passing or 0),
            )
        )

        record.poll_interval_seconds = target

    session.flush()

    return promotions


def slow_unproductive_sources(
    session: Session,
) -> list[Promotion]:
    """Read hourly every board on a one-request provider that ACE found by
    itself, still at the automatic fifteen minutes, with no passing role yet.

    The caller owns the transaction. Returned as Promotions whose new
    interval is the slower one, so the caller logs each change.
    """

    passing = (
        sa.select(
            JobRecord.source,
            JobRecord.source_account,
        )
        .join(
            JobEvaluationRecord,
            JobEvaluationRecord.job_id == JobRecord.id,
        )
        .where(
            JobEvaluationRecord.eligibility_status == "PASS",
        )
        .group_by(
            JobRecord.source,
            JobRecord.source_account,
        )
        .subquery()
    )

    rows = session.scalars(
        sa.select(JobSourceRecord)
        .outerjoin(
            passing,
            sa.and_(
                passing.c.source == JobSourceRecord.source_type,
                passing.c.source_account == JobSourceRecord.source_account,
            ),
        )
        .where(
            JobSourceRecord.enabled.is_(True),
            JobSourceRecord.source_type.in_(sorted(SINGLE_REQUEST_PROVIDERS)),
            JobSourceRecord.discovery_source.in_(sorted(FOUND_AUTOMATICALLY)),
            JobSourceRecord.poll_interval_seconds == CURATED_POLL_INTERVAL_SECONDS,
            passing.c.source.is_(None),
        )
    ).all()

    slowed: list[Promotion] = []

    for record in rows:
        slowed.append(
            Promotion(
                source_type=record.source_type,
                source_account=record.source_account,
                company_name=record.company_name,
                old_interval=record.poll_interval_seconds,
                new_interval=UNPRODUCTIVE_POLL_INTERVAL_SECONDS,
                passing_roles=0,
            )
        )

        record.poll_interval_seconds = UNPRODUCTIVE_POLL_INTERVAL_SECONDS

    session.flush()

    return slowed
