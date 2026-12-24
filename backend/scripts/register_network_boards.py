"""Register the employer boards that startup talent networks link to.

    python -m backend.scripts.register_network_boards
    python -m backend.scripts.register_network_boards --apply

Venture firms and accelerators publish their portfolio companies' open
roles, and each role links to the company's own board: Ashby,
Greenhouse, Lever, Workable, Gem. On 2026-10-29 the owner pointed at
a16z's speedrun network and asked for every startup in networks like
it, so new grad roles at startups stop going unseen. The links were
collected once, within each site's robots.txt, into
``backend/app/discovery/network_boards.json``.

A board is read once through the normal adapter before it is trusted,
as feed links are. It is added only when it reads, is not an agency's,
and holds at least one US software, machine learning or forward deployed
role today. A startup hiring engineers in the US is the one that posts
the next new grad role; a board with none would cost requests for
nothing. A board left out is not recorded, so a later run adds it once
it hires. A board the catalog already holds, enabled or not, is never
touched. A board with a role that passes today is polled every fifteen
minutes; the rest hourly, until they produce one (``coverage/cadence``).

Nothing is written without --apply.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import (
    datetime,
    timezone,
)
import json
from pathlib import Path
import time

import sqlalchemy as sa
from sqlalchemy.orm import Session

from backend.app.coverage.identity import (
    BoardEvidence, read_board_evidence, registration_identity, registration_origin, resolve_employer, shared_board_reason,
    staging_host_reason,
)
from backend.app.coverage.companies import (
    NETWORK_DISCOVERY_SOURCE,
    NETWORK_POLL_INTERVAL_SECONDS,
    SOURCE_HOSTS,
    registration_interval,
)
from backend.app.db.models import JobSourceRecord
from backend.app.discovery.detector import (
    DetectedSourceIdentity,
)
from backend.app.discovery.feed_links import (
    NamedBoard,
    board_key,
    is_transient,
    staffing_reason,
)
from backend.app.intelligence.eligibility import (
    EligibilityReasonCode,
    EligibilityStatus,
    evaluate_job,
)
from backend.app.intelligence.roles import (
    RoleFamily,
    classify_role,
)
from backend.app.scheduling.types import (
    SourceDefinition,
    SourceType,
)


DISCOVERY_SOURCE = NETWORK_DISCOVERY_SOURCE

DEFAULT_INPUT = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "discovery"
    / "network_boards.json"
)

TARGET_FAMILIES = frozenset(
    {
        RoleFamily.SOFTWARE_ENGINEERING,
        RoleFamily.AI_ML_ENGINEERING,
        RoleFamily.FORWARD_DEPLOYED_ENGINEERING,
    }
)

# Read a page of twenty at a time, so one tenant is up to a hundred
# requests on a shared edge that also serves employers ACE already
# reads. The networks link them for large public companies, not the
# startups this is for; the feed path registers them a few a run.
PAGED_PROVIDERS = frozenset(
    {
        "workday",
        "oracle_recruiting",
    }
)

# A US engineering role that is still not the trade the owner applies
# to: an internship or a contract says nothing about full-time hiring.
_NOT_FULL_TIME = frozenset(
    {
        EligibilityReasonCode.OUTSIDE_US,
        EligibilityReasonCode.NON_TARGET_ROLE,
        EligibilityReasonCode.INTERNSHIP_ROLE,
        EligibilityReasonCode.CONTRACT_ROLE,
    }
)


def settle_name(
    listed: str,
    declared: str | BoardEvidence | None,
    *,
    source_type: str = "",
    account: str = "",
    titles: Sequence[str] = (),
) -> tuple[str, str | None]:
    """Resolve one board's owner without creating a global legal alias."""
    identity = resolve_employer(
        listed, declared, source_type=source_type, account=account, titles=titles,
    )
    if identity.company is None:
        prefix = "shared" if identity.state == "shared" else "identity"
        return listed, f"{prefix}: {identity.reason}"
    return identity.company, None


@dataclass(
    frozen=True,
    slots=True,
)
class Candidate:
    """One board a network links to."""

    source_type: str

    source_account: str

    company: str

    source_host: str | None = None

    @property
    def key(
        self,
    ) -> tuple[str, str]:
        return board_key(
            self.source_type,
            self.source_account,
        )

    def definition(
        self,
    ) -> SourceDefinition:
        return SourceDefinition(
            source_type=SourceType(
                self.source_type
            ),
            source_account=self.source_account,
            company_name=self.company,
            enabled=True,
            poll_interval_seconds=registration_interval(
                self.source_type
            ),
            source_host=(
                self.source_host
                or SOURCE_HOSTS.get(
                    self.source_type
                )
            ),
        )


@dataclass(
    frozen=True,
    slots=True,
)
class Outcome:
    """What reading one candidate showed."""

    candidate: Candidate

    added: bool

    reason: str

    jobs: int = 0

    us_engineering: int = 0

    passing: int = 0

    # A 429, a 5xx or a timeout says nothing about the board.
    transient: bool = False

    identity_state: str = ''


def load_candidates(
    path: Path,
) -> list[Candidate]:
    """Read the collected boards, first company name winning."""

    payload = json.loads(
        path.read_text()
    )

    seen: dict[tuple[str, str], Candidate] = {}

    for row in payload["boards"]:
        candidate = Candidate(
            source_type=row["source_type"],
            source_account=row["source_account"],
            company=(
                row.get("company")
                or row["source_account"]
            ).strip(),
            source_host=row.get("source_host"),
        )

        seen.setdefault(
            candidate.key,
            candidate,
        )

    return list(
        seen.values()
    )


def known_boards(
    session: Session,
) -> set[tuple[str, str]]:
    """Every board the catalog holds, enabled or not."""

    return {
        board_key(
            source_type,
            source_account,
        )
        for source_type, source_account in session.execute(
            sa.select(
                JobSourceRecord.source_type,
                JobSourceRecord.source_account,
            )
        ).all()
    }


def assess(
    candidate: Candidate,
    read_board: Callable[[SourceDefinition], Sequence],
    declared_name: Callable[[Candidate, Sequence], str | BoardEvidence | None] = (
        lambda candidate, jobs: None
    ),
) -> Outcome:
    """Read one board and decide whether it earns a place."""

    shared = shared_board_reason(candidate.source_type, candidate.source_account)
    if shared:
        return Outcome(candidate=candidate, added=False, reason=f"shared: {shared}")

    test_system = staging_host_reason(candidate.source_type, candidate.source_account, candidate.source_host)
    if test_system:
        return Outcome(candidate=candidate, added=False, reason=f"test system: {test_system}")

    try:
        jobs = list(
            read_board(
                candidate.definition()
            )
        )

    except Exception as exc:
        return Outcome(
            candidate=candidate,
            added=False,
            reason=(
                f"unreadable: {type(exc).__name__}: {exc}"
            )[:200],
            transient=is_transient(
                exc
            ),
        )

    if not jobs:
        return Outcome(
            candidate=candidate,
            added=False,
            reason="empty: the board read, but holds nothing",
        )

    named = NamedBoard(
        detected=DetectedSourceIdentity(
            source_type=SourceType(
                candidate.source_type
            ),
            source_account=candidate.source_account,
            source_host=(
                candidate.definition().source_host
                or candidate.source_type
            ),
        ),
        company_name=candidate.company,
    )

    agency = staffing_reason(
        named,
        jobs,
    )

    if agency is not None:
        return Outcome(
            candidate=candidate,
            added=False,
            reason=f"staffing: {agency}",
            jobs=len(jobs),
        )

    # Only a software, machine learning or forward deployed title can
    # count, so only those go through the whole gate: a board of eight
    # hundred postings is otherwise seconds of regular expressions.
    decisions = [
        evaluate_job(
            job
        )
        for job in jobs
        if classify_role(
            job.title
        ).family
        in TARGET_FAMILIES
    ]

    us_engineering = sum(
        1
        for decision in decisions
        if decision.role_family in TARGET_FAMILIES
        and not _NOT_FULL_TIME.intersection(
            decision.reason_codes
        )
    )

    passing = sum(
        1
        for decision in decisions
        if decision.status is EligibilityStatus.PASS
    )

    if not us_engineering and not passing:
        return Outcome(
            candidate=candidate,
            added=False,
            reason="no US software or ML roles today",
            jobs=len(jobs),
        )

    try:
        evidence = declared_name(candidate, jobs)
    except Exception:
        evidence = BoardEvidence(unavailable=True)
    identity = registration_identity(candidate.company, evidence,
        source_type=candidate.source_type, account=candidate.source_account,
        source_host=candidate.source_host, jobs=jobs)
    if identity.company is None:
        return Outcome(
            candidate=candidate,
            added=False,
            reason=f"{'shared' if identity.state == 'shared' else 'identity'}: {identity.reason}",
            jobs=len(jobs),
        )

    if identity.company != candidate.company:
        candidate = Candidate(
            source_type=candidate.source_type,
            source_account=candidate.source_account,
            company=identity.company,
            source_host=candidate.source_host,
        )

    return Outcome(
        candidate=candidate,
        added=True,
        reason="hiring US engineers",
        jobs=len(jobs),
        us_engineering=us_engineering,
        passing=passing,
        identity_state=identity.state,
    )


def register(
    session: Session,
    outcome: Outcome,
    *,
    now: datetime,
    origin: str = DISCOVERY_SOURCE,
) -> bool:
    """Add one confirmed board, unless the catalog gained it meanwhile.

    The caller commits.
    """

    if not outcome.added or outcome.candidate.key in known_boards(
        session
    ):
        return False

    definition = outcome.candidate.definition()

    session.add(
        JobSourceRecord(
            source_type=definition.source_type.value,
            source_account=definition.source_account,
            company_name=definition.company_name,
            source_host=definition.source_host,
            enabled=True,
            # A board already showing a passing role is polled at its
            # provider's cadence; the rest hourly until they produce one.
            poll_interval_seconds=(
                definition.poll_interval_seconds
                if outcome.passing
                else max(
                    definition.poll_interval_seconds,
                    NETWORK_POLL_INTERVAL_SECONDS,
                )
            ),
            discovery_source=registration_origin(origin, outcome.identity_state),
            last_verified_at=now,
        )
    )

    session.flush()

    return True


def declared_name(
    candidate: Candidate,
    jobs: Sequence = (),
    *,
    fetch=None,
    fetch_text=None,
) -> BoardEvidence:
    """Dated board findings and the owner's own metadata, not the token."""
    try:
        return read_board_evidence(
            candidate.source_type, candidate.source_account,
            source_host=candidate.source_host, fetch=fetch, fetch_text=fetch_text,
            jobs=jobs,
        )
    except Exception:
        # Failure is no evidence. The lead remains unconfirmed, never gone.
        return BoardEvidence(unavailable=True)


def main(
    argv: Sequence[str] | None = None,
) -> int:
    from backend.app.db.session import SessionLocal
    from backend.app.scheduling.lasting_holds import join_gate
    from backend.app.scheduling.dispatcher import (
        build_default_source_dispatcher,
    )

    # Its reads go through the same polite gate as the scheduler's and keep
    # the same stops.
    join_gate(SessionLocal)

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--apply",
        action="store_true",
        help="register the boards found. Without it nothing is written.",
    )

    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_INPUT,
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="read at most this many unknown boards",
    )

    parser.add_argument(
        "--include-paged",
        action="store_true",
        help="also read Workday and Oracle boards (many requests each)",
    )

    parser.add_argument(
        "--pause",
        type=float,
        default=0.5,
        help="seconds between board reads",
    )

    args = parser.parse_args(
        argv
    )

    candidates = load_candidates(
        args.input
    )

    with SessionLocal() as session:
        known = known_boards(
            session
        )
        from backend.app.coverage.host_policy import PoliteReader, read_targets, refused_hosts
        reader = PoliteReader(refused_hosts(session))

    new = [
        candidate
        for candidate in candidates
        if candidate.key not in known
    ]

    paged = [
        candidate
        for candidate in new
        if candidate.source_type in PAGED_PROVIDERS
    ]

    unknown = [
        candidate
        for candidate in new
        if args.include_paged
        or candidate.source_type not in PAGED_PROVIDERS
    ][
        : args.limit
    ]

    print(
        f"{len(candidates)} boards collected, "
        f"{len(candidates) - len(new)} already in ACE, "
        f"{len(unknown)} to read"
        + (
            ""
            if args.include_paged or not paged
            else f", {len(paged)} Workday or Oracle left for --include-paged"
        )
        + ("" if args.apply else " (dry run: nothing is written)")
    )

    dispatcher = build_default_source_dispatcher()

    # A provider that answered "too many requests" is left for a later run.
    throttled: set[str] = set()

    added = 0

    for candidate in unknown:
        if candidate.source_type in throttled:
            continue

        if any(not reader.allows(f'https://{target.host}{path}')
               for target in read_targets(candidate.source_type, candidate.source_account,
                                          candidate.definition().source_host)
               for path in target.paths):
            print(f'  skip {candidate.company}: website permission is unavailable or refused', flush=True)
            continue

        outcome = assess(
            candidate,
            lambda definition: dispatcher.fetch(
                definition
            ).jobs,
            lambda candidate, jobs: declared_name(candidate, jobs,
                fetch=reader.fetch, fetch_text=reader.fetch_text),
        )

        if outcome.transient:
            throttled.add(
                candidate.source_type
            )

        if outcome.added and args.apply:
            with SessionLocal.begin() as session:
                if register(
                    session,
                    outcome,
                    now=datetime.now(
                        timezone.utc
                    ),
                ):
                    added += 1

        print(
            f"  {'ADD ' if outcome.added else 'skip'} "
            f"{candidate.company[:28]:28} "
            f"{candidate.source_type:10} "
            f"{candidate.source_account[:28]:28} "
            f"{outcome.jobs:4} jobs "
            f"{outcome.us_engineering:3} US eng "
            f"{outcome.passing:3} pass  "
            f"{outcome.reason}",
            flush=True,
        )

        time.sleep(
            args.pause
        )

    print(
        f"\nregistered {added} boards"
        if args.apply
        else "\nnothing written. Re-run with --apply to register."
    )

    if throttled:
        print(
            "throttled, read again later: "
            + ", ".join(sorted(throttled))
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(
        main()
    )
