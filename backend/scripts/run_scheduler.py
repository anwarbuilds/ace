"""Run the ACE automatic source scheduler.

Examples:

    One scheduler cycle:

        python -m backend.scripts.run_scheduler --once

    Continuous scheduler:

        python -m backend.scripts.run_scheduler

Production scheduler sources are loaded from the persistent PostgreSQL
source catalog rather than being hard-coded into Python.
"""

import argparse
import logging
import time
from collections.abc import (
    Sequence,
)
from datetime import datetime, timezone
from functools import partial

import httpx
from sqlalchemy import select

from backend.app.config import (
    get_settings,
)
from backend.app.coverage.cadence import (
    promote_productive_sources,
    slow_unproductive_sources,
)
from backend.app.coverage.diagnosis import (
    diagnose,
)
from backend.app.coverage.identity import read_board_evidence
from backend.app.coverage.host_policy import (
    PoliteReader,
    check_due_hosts,
    read_targets,
    refused_hosts,
    sync_hosts,
    without_refused_hosts,
)
from backend.app.coverage.capacity import capacity_report
from backend.app.coverage.leads import (
    check_due_leads,
    names_budget,
    sync_leads,
)
from backend.app.coverage.missed_boards import fix_latest_run
from backend.app.discovery.freehire import USER_AGENT as FREEHIRE_USER_AGENT, harvest_if_due as harvest_freehire_if_due
from backend.app.discovery.yc_names import USER_AGENT as YC_USER_AGENT, harvest_if_due as harvest_yc_if_due
from backend.app.discovery.hn_hiring import USER_AGENT as HN_USER_AGENT, read_if_due as read_hn_if_due
from backend.app.coverage.recall import MISSED_ROLE_ORIGIN, run_daily_check
from backend.app.coverage.recovery import (
    recover_dark_sources,
)
from backend.app.adapters.simplify import (
    FEED_URLS,
    is_in_scope,
)
from backend.app.adapters.workday import PACE as WORKDAY_PACE
from backend.app.adapters.workday import PAGE_PACE as WORKDAY_PAGE_PACE
from backend.app.scheduling.holds import HOLDS
from backend.app.scheduling.lasting_holds import checks_in_row, lasting_hold, remember_hold
from backend.app.scheduling.pace_record import remember_pace
from backend.app.discovery.feed_links import (
    BOARDS_PER_RUN,
    find_unregistered_boards,
    read_boards,
    register_confirmed_boards,
    split_links,
    stored_feed_postings,
)
from backend.app.runners.prefilter import (
    build_detail_predicate,
)
from backend.app.db.models import (
    SourceState,
)
from backend.app.db.session import (
    SessionLocal,
)
from backend.app.evaluation.freshness import (
    FreshnessPolicy,
)
from backend.app.alerts.service import (
    send_pending,
)
from backend.app.matching.service import (
    score_unscored_jobs,
)
from backend.app.persistence.sessions import (
    record_attempts,
    record_check,
    record_discoveries,
)
from backend.app.coverage.companies import LEAD_DISCOVERY_SOURCE
from backend.scripts.register_network_boards import (
    Candidate,
    assess,
    declared_name,
    known_boards,
    register as register_board,
)
from backend.app.scheduling.runtime import SINGLE_SITE_LIMITS
from backend.app.scheduling import (
    SchedulerRuntime,
    SourceDefinition,
    SourceRegistry,
    SourceType,
    build_default_source_dispatcher,
    load_source_registry,
    poll_source_once,
)


LOGGER = logging.getLogger(
    "ace.scheduler.cli"
)


# Feed links are checked for new boards, and productive boards promoted,
# every half hour; dark boards are diagnosed every six.
MAINTENANCE_SECONDS = 30 * 60

DARK_CHECK_SECONDS = 6 * 60 * 60

# Boards whose feed postings could pass for the user, read in one run.
# A ceiling against a runaway, not an expected number: the first run
# found about 170.
URGENT_BOARDS_PER_RUN = 500


def _positive_integer(
    value: str,
) -> int:
    """Parse one strictly positive command-line integer."""

    try:
        parsed = int(
            value
        )

    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "value must be an integer"
        ) from exc

    if parsed <= 0:
        raise argparse.ArgumentTypeError(
            "value must be greater than zero"
        )

    return parsed


def select_source_registry(
    registry: SourceRegistry,
    *,
    source_type: str | None,
    source_account: str | None,
    limit: int | None,
) -> SourceRegistry:
    """Select a deterministic scheduler subset for diagnostics."""

    if (
        source_account is not None
        and source_type is None
    ):
        raise ValueError(
            "--source-account requires --source-type."
        )

    selected = (
        registry.enabled_sources
    )

    if source_type is not None:
        normalized_source_type = (
            SourceType(
                source_type
            )
        )

        selected = tuple(
            source
            for source in selected
            if (
                source.source_type
                == normalized_source_type
            )
        )

    if source_account is not None:
        normalized_source_account = (
            source_account.strip()
        )

        if not normalized_source_account:
            raise ValueError(
                "--source-account must not be blank."
            )

        selected = tuple(
            source
            for source in selected
            if (
                source.source_account
                == normalized_source_account
            )
        )

    if limit is not None:
        selected = (
            selected[
                :limit
            ]
        )

    return SourceRegistry(
        selected
    )


def build_parser() -> (
    argparse.ArgumentParser
):
    """Build the scheduler command-line parser."""

    parser = argparse.ArgumentParser(
        description=(
            "Run the ACE automatic "
            "job-source scheduler."
        )
    )

    parser.add_argument(
        "--once",
        action="store_true",
        help=(
            "Run currently due sources "
            "once and exit."
        ),
    )

    parser.add_argument(
        "--limit",
        type=_positive_integer,
        default=None,
        help=(
            "Maximum number of enabled "
            "sources to run."
        ),
    )

    parser.add_argument(
        "--source-type",
        choices=tuple(
            source_type.value
            for source_type in SourceType
        ),
        default=None,
        help=(
            "Restrict polling to one ATS "
            "provider family."
        ),
    )

    parser.add_argument(
        "--source-account",
        default=None,
        help=(
            "Restrict polling to one source "
            "account. Requires --source-type."
        ),
    )

    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=(
            "DEBUG",
            "INFO",
            "WARNING",
            "ERROR",
            "CRITICAL",
        ),
        help="Python logging level.",
    )

    return parser


def configure_logging(
    *,
    level: str,
) -> None:
    """Configure scheduler console logging."""

    logging.basicConfig(
        level=getattr(
            logging,
            level,
        ),
        format=(
            "%(asctime)s "
            "%(levelname)s "
            "%(name)s "
            "%(message)s"
        ),
    )


def main(
    argv: Sequence[
        str
    ] | None = None,
) -> int:
    """Run the ACE scheduler."""

    parser = build_parser()

    args = parser.parse_args(
        argv
    )

    configure_logging(
        level=args.log_level
    )

    # Every request this process sends goes through the polite gate: one
    # name, robots.txt and its Content Signals asked first, one request a
    # second per site (backend/app/polite.py).
    from backend.app.polite import install as install_polite_gate

    # Workday's stop (a day after each bot check, kept through restarts) is the
    # gate's too, so no reader in this process reaches a Workday site during it.
    # Every Workday career site, as the gate counts sites (polite.site_of).
    install_polite_gate().share_hold(("myworkdayjobs.com", "myworkdaysite.com"), HOLDS["workday"])

    settings = get_settings()


    def respecting_refusals(
        loaded: SourceRegistry,
    ) -> SourceRegistry:
        """Take refused hosts out of polling, once the owner has turned
        that on. Off, a refused host is reported and still polled."""

        if not settings.host_policy_enforce:
            return loaded

        with SessionLocal() as session:
            refused = refused_hosts(
                session
            )

        return SourceRegistry(
            tuple(
                without_refused_hosts(
                    loaded.enabled_sources,
                    refused,
                )
            )
        )

    with SessionLocal() as session:
        registry = respecting_refusals(
            load_source_registry(
                session
            )
        )

    try:
        registry = (
            select_source_registry(
                registry,
                source_type=(
                    args.source_type
                ),
                source_account=(
                    args.source_account
                ),
                limit=args.limit,
            )
        )

    except ValueError as exc:
        parser.error(
            str(
                exc
            )
        )

    dispatcher = (
        build_default_source_dispatcher()
    )

    freshness_policy = FreshnessPolicy(
        max_posting_age_days=(
            settings
            .max_alert_posting_age_days
        ),
        alert_on_unknown_posting_age=(
            settings
            .alert_on_unknown_posting_age
        ),
    )

    LOGGER.info(
        (
            "ace_freshness_policy "
            "max_posting_age_days=%d "
            "alert_on_unknown_posting_age=%s"
        ),
        freshness_policy
        .max_posting_age_days,
        freshness_policy
        .alert_on_unknown_posting_age,
    )

    def poll_source(
        source: SourceDefinition,
    ):
        return poll_source_once(
            source=source,
            fetcher=dispatcher,
            transaction_factory=(
                SessionLocal
            ),
            freshness_policy=(
                freshness_policy
            ),
        )

    def send_alerts() -> None:
        """Email any pull that has finished and not been alerted yet.

        Runs every cycle, which is cheap: the query asks for pulls with
        no notified_at, which is almost always empty.
        """

        with SessionLocal.begin() as session:
            sent = send_pending(
                session,
            )

        if sent:
            LOGGER.info(
                "alerts_sent count=%d",
                sent,
            )

    def record_cycle(
        *,
        started_at,
        checks_since,
        activity_since=None,
    ) -> None:
        """Group anything this cycle discovered into a run, and record
        how much the run has checked so far."""

        # Score what this cycle found against the active resume before
        # the pull is recorded and alerted, so the queue, the job page
        # and the email carry a match instead of "n/a". Uploads still
        # rescore the corpus; this keeps up with what arrives after.
        with SessionLocal.begin() as session:
            scored = score_unscored_jobs(
                session
            )

        if scored:
            LOGGER.info(
                "jobs_scored count=%d",
                scored,
            )

        with SessionLocal.begin() as session:
            run = record_discoveries(
                session,
                since=started_at,
            )

            # Nothing found, but ACE looked, and the log is read to find
            # out whether it did.
            checked = run or record_check(
                session
            )

            boards, postings = checks_since(
                checked.started_at
            )

            # Never lowered: after a restart the scheduler remembers
            # nothing read before it, and the pull already counted it.
            checked.boards_checked = max(
                checked.boards_checked or 0,
                boards,
            )

            checked.postings_checked = max(
                checked.postings_checked or 0,
                postings,
            )

            if activity_since is not None:
                record_attempts(
                    checked,
                    activity_since(
                        checked.started_at
                    ),
                )

        if run is not None:
            LOGGER.info(
                (
                    "discovery_run_updated "
                    "session_id=%s "
                    "jobs_discovered=%d "
                    "qualifying=%d"
                ),
                run.id,
                run.jobs_discovered,
                run.qualifying_discovered,
            )

    def reload_registry() -> SourceRegistry:
        """Read the source list again, in its own short session.

        Called between cycles so a company registered from the
        interface starts being polled without a restart. Kept subject
        to the same --source-type/--source-account selection as the
        first load, or a diagnostic run narrowed to one source would
        quietly widen to all of them.
        """

        with SessionLocal() as session:
            return select_source_registry(
                respecting_refusals(
                    load_source_registry(
                        session
                    )
                ),
                source_type=(
                    args.source_type
                ),
                source_account=(
                    args.source_account
                ),
                limit=args.limit,
            )

    def last_polled() -> dict[
        tuple[str, str],
        datetime,
    ]:
        """When each source last polled successfully, from source_states."""

        with SessionLocal() as session:
            return {
                (
                    source,
                    source_account,
                ): last_success_at
                for (
                    source,
                    source_account,
                    last_success_at,
                ) in session.execute(
                    select(
                        SourceState.source,
                        SourceState.source_account,
                        SourceState.last_success_at,
                    )
                ).all()
            }

    def register_feed_boards() -> None:
        """Read and register the boards feed links name that ACE has
        never known -- the step that, run by hand, had not run since
        early September, which is how Chewy's board went unread."""

        postings: list[tuple[str, str, str]] = []

        current_wanted: list[tuple[str, str, str]] = []

        try:
            with httpx.Client(
                timeout=60,
                headers={
                    "User-Agent": (
                        "ACE/0.1 "
                        "(personal career-intelligence project)"
                    ),
                },
            ) as client:
                for feed_url in FEED_URLS.values():
                    for entry in client.get(
                        feed_url
                    ).json():
                        if not (
                            isinstance(entry, dict)
                            and entry.get("active")
                        ):
                            continue

                        posting = (
                            str(entry.get("url") or ""),
                            str(entry.get("company_name") or ""),
                            str(entry.get("title") or ""),
                        )

                        # Today's in-scope postings lead the queue.
                        (
                            current_wanted
                            if is_in_scope(entry)
                            else postings
                        ).append(
                            posting
                        )

        except (httpx.HTTPError, ValueError):
            # Stored links still count; today's listing is tried again
            # next time.
            LOGGER.warning(
                "feed_listing_unavailable",
                exc_info=True,
            )

        with SessionLocal() as session:
            postings.extend(
                stored_feed_postings(
                    session
                )
            )

            wanted, rest = split_links(
                current_wanted + postings,
                could_pass=lambda company, title: (
                    build_detail_predicate(
                        source="simplify",
                        company_name=company,
                    )(
                        title
                    )
                ),
            )

            urgent = find_unregistered_boards(
                session,
                wanted,
                limit=URGENT_BOARDS_PER_RUN,
            )

            urgent_keys = {
                board.key
                for board in urgent
            }

            boards = urgent + [
                board
                for board in find_unregistered_boards(
                    session,
                    rest,
                    limit=(
                        BOARDS_PER_RUN
                        + len(urgent)
                    ),
                )
                if board.key not in urgent_keys
            ][
                :BOARDS_PER_RUN
            ]

        if not boards:
            return

        # A provider that answered "too many requests" is left alone for
        # the rest of the run; its boards are read on a later one.
        throttled: set[str] = set()

        with SessionLocal() as session:
            refused = refused_hosts(
                session
            )

        # One board at a time, each saved as soon as it is read: a run
        # through a backlog of 170 boards takes the better part of an
        # hour, and a restart must not throw away what it had done.
        for board in boards:
            provider = board.detected.source_type.value

            if provider in throttled:
                continue

            # A refused host is never read for a new board.
            if any(
                target.host in refused
                for target in read_targets(
                    provider,
                    board.detected.source_account,
                    board.detected.source_host,
                )
            ):
                LOGGER.info(
                    "feed_board_on_refused_host source=%s/%s",
                    provider,
                    board.detected.source_account,
                )

                continue

            reader = PoliteReader(refused)
            [outcome] = read_boards(
                [board],
                lambda definition: dispatcher.fetch(
                    definition
                ).jobs,
                lambda board, jobs: read_board_evidence(
                    board.detected.source_type.value, board.detected.source_account,
                    source_host=board.detected.source_host,
                    fetch=reader.fetch, fetch_text=reader.fetch_text,
                    jobs=jobs,
                ),
            )

            with SessionLocal.begin() as session:
                added = register_confirmed_boards(
                    session,
                    [outcome],
                )

            if outcome.transient:
                throttled.add(
                    provider
                )

                LOGGER.info(
                    (
                        "feed_board_deferred "
                        "company=%r source=%s/%s reason=%r"
                    ),
                    outcome.board.company_name,
                    provider,
                    outcome.board.detected.source_account,
                    outcome.error,
                )

            elif added:
                LOGGER.warning(
                    (
                        "source_registered_from_feed "
                        "company=%r source=%s/%s postings=%d"
                    ),
                    outcome.board.company_name,
                    outcome.board.detected.source_type.value,
                    outcome.board.detected.source_account,
                    outcome.job_count,
                )

            else:
                LOGGER.info(
                    (
                        "feed_board_not_registered "
                        "company=%r source=%s/%s reason=%r"
                    ),
                    outcome.board.company_name,
                    outcome.board.detected.source_type.value,
                    outcome.board.detected.source_account,
                    outcome.error,
                )

    def now_utc() -> datetime:
        return datetime.now(
            timezone.utc
        )

    def keep_lead_ledger() -> None:
        """Keep the lead ledger and host verdicts current.

        Reads and records, and adds a board that passed every check (owner
        request, November 12, 2026). Runs on its own terms so a failure
        cannot cost the dark-board recovery.
        """

        if not settings.lead_ledger_enabled:
            return

        with SessionLocal.begin() as session:
            new_hosts = sync_hosts(
                session,
                now=now_utc(),
            )

        with SessionLocal.begin() as session:
            synced = sync_leads(
                session,
                now=now_utc(),
            )

        hosts_checked = check_due_hosts(
            SessionLocal,
            now=now_utc,
        )

        with SessionLocal() as session:
            reader = PoliteReader(
                refused_hosts(
                    session
                )
            )

        def assess_board(
            board: dict,
            company: str,
        ):
            return assess(
                Candidate(
                    source_type=board["source_type"],
                    source_account=board["source_account"],
                    company=company,
                    source_host=board.get("source_host"),
                ),
                lambda definition: dispatcher.fetch(
                    definition
                ).jobs,
                partial(
                    declared_name,
                    fetch=reader.fetch,
                    fetch_text=reader.fetch_text,
                ),
            )

        def add_board(session, outcome) -> bool:
            added = register_board(
                session,
                outcome,
                now=now_utc(),
                origin=LEAD_DISCOVERY_SOURCE,
            )

            if added:
                LOGGER.info(
                    "lead_board_added company=%r source=%s/%s us_roles=%d passing=%d",
                    outcome.candidate.company,
                    outcome.candidate.source_type,
                    outcome.candidate.source_account,
                    outcome.us_engineering,
                    outcome.passing,
                )

            return added

        # Thirty names a run while ACE keeps up, five while it is behind
        # (owner, 2026-12-02); a capacity read that fails counts as behind.
        try:
            with SessionLocal() as session:
                keeping_up = bool(
                    capacity_report(
                        session,
                        now=now_utc(),
                    )["keeping_up"]
                )

        except Exception:
            LOGGER.warning(
                "lead_capacity_unavailable",
                exc_info=True,
            )

            keeping_up = None

        names_per_run = names_budget(
            keeping_up
        )

        started = time.monotonic()

        checked = check_due_leads(
            SessionLocal,
            now=now_utc,
            names_per_run=names_per_run,
            assess_board=assess_board,
            register_board=(
                add_board
                if settings.lead_auto_add_enabled
                else None
            ),
            diagnose_name=lambda company, hosts=(): diagnose(
                company,
                fetch=reader.fetch,
                fetch_text=reader.fetch_text,
                post=reader.post,
                refuses=reader.refuses,
                hosts=hosts,
            ),
        )

        LOGGER.info(
            (
                "lead_ledger_updated "
                "leads=%d leads_new=%d hosts_new=%d hosts_checked=%d "
                "boards_read=%d names_searched=%d refused=%d deferred=%d "
                "added=%d states=%s names_budget=%d keeping_up=%s "
                "check_seconds=%.1f stopped_early=%s"
            ),
            synced.total,
            synced.created,
            new_hosts,
            hosts_checked,
            checked.boards,
            checked.names,
            checked.refused,
            checked.deferred,
            checked.added,
            checked.states,
            names_per_run,
            keeping_up,
            time.monotonic() - started,
            checked.stopped_early,
        )

    def fix_missed_boards() -> None:
        """Try the boards the daily score's missed roles link, once a day."""

        with SessionLocal() as session:
            refused = refused_hosts(
                session
            )

        reader = PoliteReader(
            refused
        )

        def known() -> set:
            with SessionLocal() as session:
                return set(
                    known_boards(
                        session
                    )
                )

        def allows(source_type, account, host) -> bool:
            return all(
                reader.allows(f"https://{target.host}{path}")
                for target in read_targets(source_type, account, host)
                for path in target.paths
            )

        def try_board(source_type, account, company, host):
            return assess(
                Candidate(
                    source_type=source_type,
                    source_account=account,
                    company=company,
                    source_host=host,
                ),
                lambda definition: dispatcher.fetch(
                    definition
                ).jobs,
                partial(
                    declared_name,
                    fetch=reader.fetch,
                    fetch_text=reader.fetch_text,
                ),
            )

        fix_latest_run(
            SessionLocal,
            now=now_utc(),
            known=known,
            allows=allows,
            try_board=try_board,
            register=lambda session, outcome: register_board(
                session,
                outcome,
                now=now_utc(),
                origin=MISSED_ROLE_ORIGIN,
            ),
        )

    def harvest_freehire() -> None:
        """Once a week, FreeHire's boards for US software postings become leads (DIS-02)."""

        with SessionLocal() as session:
            reader = PoliteReader(
                refused_hosts(
                    session
                )
            )

        with httpx.Client(
            headers={"User-Agent": FREEHIRE_USER_AGENT, "Accept": "application/json"},
            timeout=30.0,
            follow_redirects=False,
        ) as client:
            harvest_freehire_if_due(
                SessionLocal,
                now=now_utc(),
                allows=reader.allows,
                get=client.get,
            )

    def harvest_yc() -> None:
        """Once a day, YC companies marked hiring become name leads, from a public list on GitHub (DIS-06)."""

        with SessionLocal() as session:
            reader = PoliteReader(
                refused_hosts(
                    session
                )
            )

        with httpx.Client(
            headers={"User-Agent": YC_USER_AGENT, "Accept": "application/json"},
            timeout=30.0,
            follow_redirects=False,
        ) as client:
            harvest_yc_if_due(
                SessionLocal,
                now=now_utc(),
                allows=reader.allows,
                get=client.get,
            )

    def read_hn() -> None:
        """Every six hours, the companies in Hacker News's Who is hiring? thread become leads (DIS-11)."""

        with SessionLocal() as session:
            reader = PoliteReader(
                refused_hosts(
                    session
                )
            )

        with httpx.Client(
            headers={"User-Agent": HN_USER_AGENT, "Accept": "application/json"},
            timeout=30.0,
            follow_redirects=False,
        ) as client:
            read_hn_if_due(
                SessionLocal,
                now=now_utc(),
                allows=reader.allows,
                get=client.get,
            )

    # When dark boards were last diagnosed. That reads companies'
    # websites, so it keeps its six-hour rhythm while the rest of the
    # maintenance runs every half hour.
    dark_checked = [
        0.0,
    ]

    def maintain() -> None:
        """Register boards feed links name, speed up productive boards,
        and -- every six hours -- follow ones that stopped answering.

        Dark boards are logged at warning either way: a board found
        dark is exactly the thing that went unnoticed for seventeen
        days.
        """

        # A lasting Workday hold is written down again each run, in case a
        # concurrent write to the same daily record dropped it.
        HOLDS["workday"].record_lasting()

        # The pace ACE really asks of its boards, for the capacity box
        # (owner, 2026-12-04).
        try:
            pace = runtime.pace_summary()
            with SessionLocal.begin() as session:
                remember_pace(session, pace, now=now_utc())
        except Exception:
            LOGGER.warning("scheduler_pace_not_recorded", exc_info=True)

        # The daily score goes first: reading feed boards and leads can wait
        # on Workday's pace for hours, which made the Nov 17 score six hours
        # late and kept the Nov 18 one from running.
        if settings.recall_check_enabled:
            try:
                run_daily_check(
                    SessionLocal,
                    now=now_utc(),
                )

            except Exception:
                LOGGER.exception(
                    "recall_check_failed"
                )

            # Then, once a day, the boards behind the roles it missed, through
            # the same checks as every added board (owner, November 22).
            if settings.lead_auto_add_enabled:
                try:
                    fix_missed_boards()

                except Exception:
                    LOGGER.exception(
                        "missed_boards_failed"
                    )

            # And once a week, the boards FreeHire names become leads, which
            # the lead check reads before it adds any (owner, November 22).
            if settings.freehire_harvest_enabled and settings.lead_ledger_enabled:
                try:
                    harvest_freehire()

                except Exception:
                    LOGGER.exception(
                        "freehire_harvest_failed"
                    )

            # And once a day, YC companies marked hiring become name leads,
            # from a public list; YC's own site is never opened (owner,
            # November 27).
            if settings.yc_names_enabled and settings.lead_ledger_enabled:
                try:
                    harvest_yc()

                except Exception:
                    LOGGER.exception(
                        "yc_names_failed"
                    )

            # And every six hours, the month's Hacker News Who is hiring?
            # thread, through its public API (owner, November 28).
            if settings.hn_hiring_enabled and settings.lead_ledger_enabled:
                try:
                    read_hn()

                except Exception:
                    LOGGER.exception(
                        "hn_hiring_failed"
                    )

        register_feed_boards()

        with SessionLocal.begin() as session:
            promotions = promote_productive_sources(
                session
            )

            slowed = slow_unproductive_sources(
                session
            )

        for change in slowed:
            LOGGER.info(
                (
                    "source_slowed "
                    "company=%r source=%s/%s "
                    "passing_roles=0 "
                    "interval_seconds=%d->%d "
                    "reason=found_automatically_no_passing_role"
                ),
                change.company_name,
                change.source_type,
                change.source_account,
                change.old_interval,
                change.new_interval,
            )

        for promotion in promotions:
            LOGGER.info(
                (
                    "source_promoted "
                    "company=%r source=%s/%s "
                    "passing_roles=%d "
                    "interval_seconds=%d->%d"
                ),
                promotion.company_name,
                promotion.source_type,
                promotion.source_account,
                promotion.passing_roles,
                promotion.old_interval,
                promotion.new_interval,
            )

        try:
            keep_lead_ledger()

        except Exception:
            LOGGER.exception(
                "lead_ledger_failed"
            )

        if time.monotonic() - dark_checked[0] < DARK_CHECK_SECONDS:
            return

        dark_checked[0] = time.monotonic()

        with SessionLocal.begin() as session:
            recoveries = recover_dark_sources(
                session
            )

        for recovery in recoveries:
            dark = recovery.dark

            if recovery.replaced_by is not None:
                LOGGER.warning(
                    (
                        "source_replaced "
                        "company=%r old=%s/%s new=%s/%s "
                        "closed_jobs=%d"
                    ),
                    dark.company_name,
                    dark.source_type,
                    dark.source_account,
                    *recovery.replaced_by,
                    recovery.closed_jobs,
                )

                continue

            LOGGER.warning(
                (
                    "source_dark "
                    "company=%r source=%s/%s "
                    "dark_since=%s outcome=%s"
                ),
                dark.company_name,
                dark.source_type,
                dark.source_account,
                dark.dark_since.isoformat(),
                recovery.diagnosis.outcome,
            )

    # A Workday bot check's day is written down the moment it starts and read
    # back here, so a restart never lifts it (owner, 2026-12-02).
    def record_workday_hold(until: datetime, count: int) -> None:
        with SessionLocal.begin() as session:
            if not remember_hold(
                session, "workday", until=until, now=datetime.now(timezone.utc), checks_in_row=count
            ):
                LOGGER.warning("workday_hold_not_recorded reason=no_daily_record")

    HOLDS["workday"].keep_lasting_with(record_workday_hold)

    try:
        with SessionLocal() as session:
            held_until = lasting_hold(session, "workday", now=datetime.now(timezone.utc))
            # Bot checks in a row double the next stop (owner, 2026-12-04).
            HOLDS["workday"].resume_checks_in_row(
                checks_in_row(session, "workday", now=datetime.now(timezone.utc))
            )
    except Exception:
        # Not knowing must not start Workday early: the log says so, and the
        # first bot check holds it again.
        LOGGER.exception("workday_hold_unreadable")
        held_until = None

    if held_until is not None:
        now = datetime.now(timezone.utc)
        HOLDS["workday"].hold_lasting((held_until - now).total_seconds(), now=now, record=False)
        LOGGER.info(
            "workday_hold_resumed until=%s checks_in_row=%d",
            held_until.isoformat(),
            HOLDS["workday"].checks_in_row(),
        )

    # The polite gate's stops after a bot check on other sites survive a
    # restart too, and a site that challenges again is left longer each time
    # (2026-12-16: two sites were asked again within the hour after a release).
    from backend.app import polite
    from backend.app.scheduling.lasting_holds import SITE_PREFIX, site_holds

    gate = polite.installed()

    def record_site_hold(site: str, until: datetime, count: int) -> None:
        with SessionLocal.begin() as session:
            if not remember_hold(
                session, SITE_PREFIX + site, until=until, now=datetime.now(timezone.utc), checks_in_row=count
            ):
                LOGGER.warning("polite_hold_not_recorded site=%s reason=no_daily_record", site)

    if gate is not None:
        gate.record_hold = record_site_hold
        try:
            with SessionLocal() as session:
                kept = site_holds(session, now=datetime.now(timezone.utc))
        except Exception:
            LOGGER.exception("polite_holds_unreadable")
            kept = {}
        resumed = sum(gate.restore_hold(site, until, count) for site, (until, count) in kept.items())
        LOGGER.info("polite_holds_resumed held=%d remembered=%d", resumed, len(kept))

    # Workday's paces climb only while Workday answers, up to this top: one
    # for its job API, one for its career sites' sitemaps and posting pages.
    WORKDAY_PACE.set_top(settings.scheduler_workday_pace_max)
    WORKDAY_PAGE_PACE.set_top(settings.scheduler_workday_pace_max)

    runtime = SchedulerRuntime(
        registry=registry,
        poller=poll_source,
        concurrency=settings.scheduler_workers,
        # One worker at a time on a platform that serves every board from
        # one site (the polite gate's one request a second), then the
        # configured limits.
        platform_limits={
            **SINGLE_SITE_LIMITS,
            **settings.scheduler_platform_limit_map,
        },
        # A Workday pause holds every reader in this process, sweeps too.
        holds=HOLDS,
        cycle_recorder=record_cycle,
        alert_sender=send_alerts,
        reload_registry=reload_registry,
        maintenance=maintain,
        maintenance_interval_seconds=(
            MAINTENANCE_SECONDS
        ),
        # --once is how a person asks for everything now, so it does
        # not wait out anyone's interval.
        last_polled=(
            None
            if args.once
            else last_polled
        ),
    )

    if runtime.source_count == 0:
        LOGGER.error(
            "ace_scheduler_no_enabled_sources"
        )

        return 1

    LOGGER.info(
        (
            "ace_scheduler_ready "
            "enabled_sources=%d "
            "workers=%d "
            "platform_limits=%s "
            "workday_pace_max=%.0f "
            "workday_reading=sitemap_and_api "
            "workday_tls=standard"
        ),
        runtime.source_count,
        settings.scheduler_workers,
        settings.scheduler_platform_limits,
        settings.scheduler_workday_pace_max,
    )

    try:
        if args.once:
            result = (
                runtime.run_due_sources()
            )

            LOGGER.info(
                (
                    "ace_scheduler_once_completed "
                    "attempted=%d "
                    "succeeded=%d "
                    "failed=%d"
                ),
                result.attempted_count,
                result.succeeded_count,
                result.failed_count,
            )

            return (
                0
                if result.failed_count == 0
                else 1
            )

        runtime.run_forever()

    except KeyboardInterrupt:
        LOGGER.info(
            (
                "ace_scheduler_interrupted "
                "reason=keyboard_interrupt"
            )
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(
        main()
    )
