"""Automatic polling runtime for ACE scheduled job sources.

This module owns scheduling only.

It deliberately does not know how Greenhouse works, how jobs are
persisted, how eligibility is evaluated, or how email is delivered.

Its responsibilities are:

    - determine which configured sources are due
    - execute due sources, several at a time
    - isolate one source failure from other sources
    - reschedule every attempted source
    - sleep efficiently between due times
    - emit useful structured log messages

Sources are polled concurrently because they are independent: different
hosts, different database rows, one transaction each. Sequential polling
meant a single slow employer blocked every other source behind it -- one
measured poll took 949 seconds while the median was 0.23.

Concurrency is bounded well below the database pool size, and each
worker holds a connection only for its own short transaction. The limit
is deliberately modest: these are other people's careers sites, and the
goal is to stop one of them blocking the rest, not to hammer all of
them at once.

Nor does a cycle wait for the slowest source it started. It waits up to
a budget; a source still running after that carries on in the
background, reschedules itself when it finishes, and is not started
again until it has. Waiting for every source meant every source waited
for the slowest: Accenture's poll takes six minutes every fifteen, and
for those six minutes nothing else was polled -- the five-minute
sources, which exist to catch a posting early, included.

Provider fetching and transactional source processing remain delegated
to the existing scheduling service.
"""

import logging
import math
from collections.abc import (
    Callable,
    Mapping,
)
import threading
import time
from collections import Counter, deque
from datetime import (
    datetime,
    timedelta,
    timezone,
)
from concurrent.futures import (
    ThreadPoolExecutor,
    wait,
)
from dataclasses import dataclass
from typing import Protocol

from backend.app.scheduling.registry import (
    SourceRegistry,
)
from backend.app.scheduling.service import (
    SourcePollResult,
)
from backend.app.scheduling.types import (
    SourceDefinition,
)
from backend.app.scheduling.holds import (
    PlatformHeld,
    PlatformHold,
)


LOGGER = logging.getLogger(
    "ace.scheduler"
)


# Bounded below the SQLAlchemy pool (twelve, plus eight overflow) so a full
# cycle cannot exhaust database connections. Six until 2026-10-29, when
# all six were measured busy all the time -- most of it Workday paging and
# Workable refusals -- with the CPU mostly idle, and boards meant for
# fifteen minutes were read every twenty to twenty-five.
DEFAULT_CONCURRENCY = 8


# A suspend shorter than this is not worth a line in the log: a
# laptop lid closed for half a minute is not the hour-long gap that
# makes a person ask whether the scheduler died.
SUSPEND_REPORTING_SECONDS = 120


# Statuses a provider uses to say "not you", as opposed to "not now".
# 405 is here because that is what Eightfold's edge answered, on every
# tenant at once, minutes after ACE swept all of its boards three times
# in twenty minutes -- the same GET that had returned 200 moments
# before.
REFUSAL_STATUSES = frozenset(
    {
        401,
        403,
        405,
        429,
    }
)


# A board that has answered "not found" or an empty list on every read for a
# day is asked every six hours, and after a week once a day (owner,
# 2026-12-02): about two dozen gone boards were asked every five or fifteen
# minutes, a thousand times each in four days. "Every read" is measured from
# its last good read (source_states, kept across restarts) or, for a board
# never read, from its first failure in this process. The first good read
# puts it straight back on its plan. Nothing is ever closed on such an
# answer: only a complete snapshot closes postings.
GONE_STATUSES = frozenset(
    {
        404,
        410,
    }
)

GONE_SLOW_AFTER = timedelta(
    days=1,
)

GONE_SLOW_SECONDS = 6 * 60 * 60

GONE_DAILY_AFTER = timedelta(
    days=7,
)

GONE_DAILY_SECONDS = 24 * 60 * 60

# The words persistence raises for an empty answer (persistence/service.py),
# matched rather than imported because this module keeps no database import.
EMPTY_SNAPSHOT_WORDS = "empty source snapshot"


# A failure marks a pull "Partial" only when its board was reading fine: a
# good read within this window, or a board this process has not yet seen
# failing that long. Boards already known to fail (gone boards, a platform
# that refuses ACE for days), a platform's own pause (PlatformHeld) and a
# "too many requests" answer are listed on Coverage and no longer mark every
# pull (owner, 2026-12-02).
NEW_FAILURE_WITHIN = timedelta(
    days=1,
)


# A refused source is asked again at twice its interval, then four
# times, and so on up to this. Asking on the usual schedule would keep
# knocking on a door that has just been shut, and can keep it shut.
REFUSAL_BACKOFF_CAP_SECONDS = 6 * 60 * 60


# Providers whose tenants all sit behind one edge, keyed by source type.
# Their boards are polled one at a time. Eightfold answers ten postings
# a page whatever is asked for, so one large board is two or three
# hundred requests; several at once, from one address, is a burst. On
# 2026-10-04 Eightfold answered 405 on every tenant at once after three
# such sweeps in twenty minutes.
SHARED_EDGE = {
    "eightfold": "eightfold",
    "eightfold_pcsx": "eightfold",
}


# How many boards of one slow platform may hold a worker at once. Measured
# on 2026-11-09: a Workday read held a worker for 11 seconds and an Oracle
# read for 17, against half a second for Greenhouse and a quarter for
# Ashby. With every due board in one first-come line, Workday held 69% of
# worker time and every board, quick or slow, started about four minutes
# after it was due. A platform at its limit waits its turn while quick
# boards go ahead; boards behind a shared edge still go one at a time.
# Workday went to 3 on 2026-11-17, after it began refusing most requests.
PLATFORM_LIMITS = {
    "workday": 3,
    "oracle_recruiting": 2,
}


# Platforms that serve every board from one site. The polite gate lets one
# request a second reach a site (backend/app/polite.py, 2026-12-15), so a
# second worker on one of these would only wait for the first: one at a
# time, and the other workers stay free for every other site. The scheduler
# adds these to its configured limits (SCHEDULER_PLATFORM_LIMITS), which win.
SINGLE_SITE_LIMITS = {
    lane: 1
    for lane in (
        "greenhouse", "ashby", "lever", "smartrecruiters", "rippling", "paylocity", "bamboohr", "icims",
        "pinpoint", "jazzhr", "recruitee", "applicantpro", "careerplug", "trakstar", "applicantstack",
        "freshteam", "trinethire", "polymer", "clearcompany", "teamtailor", "gem",
    )
}


# Platforms whose "too many requests" covers every board ACE reads there,
# not one. From 2026-11-14 Workday answered 429 more and more often, and
# from 2026-11-16 about 07:00Z to most requests: each of 975 boards backed
# off on its own while the others kept asking, which kept the limit in
# place. Now a few refusals close together pause the whole platform; its
# boards stay due and go first, oldest due first, when the pause ends.
LANE_PAUSES = frozenset(
    {
        "workday",
    }
)

# This many refusals within the window pause the platform, but only when it
# answered nothing in that window. On 2026-11-17 Workday answered about half
# of ACE's requests: pausing on any three refusals then read almost nothing,
# while each refused board's own backoff already slows ACE down.
LANE_REFUSALS_TO_PAUSE = 3
LANE_REFUSAL_WINDOW_SECONDS = 5 * 60

# The first pause, doubled by each pause before the platform answers
# again, up to the cap. A success after a pause starts over.
LANE_PAUSE_FIRST_SECONDS = 10 * 60
LANE_PAUSE_CAP_SECONDS = 2 * 60 * 60

# On a paused platform one board's own backoff is kept short: the pause
# does the waiting, and a board must not sit for six hours after the
# platform answers again.
LANE_BOARD_BACKOFF_CAP_SECONDS = 60 * 60


# A big board is read in many pages: Workday lists twenty postings a
# request, so a 2,000-posting board is a hundred requests a read. A board
# that listed at least this many postings waits at least this long
# between reads; small boards keep their own plan.
BIG_BOARD_CADENCE = {
    "workday": (
        200,
        60 * 60,
    ),
}


# Platforms whose boards take turns by worth while the platform limits ACE:
# a board read every fifteen minutes (one that has had a role passing the
# owner's filters, coverage/cadence.py) goes before a slower one. A slower
# board overdue this long goes first anyway, so none is starved.
PRIORITY_LANES = frozenset(
    {
        "workday",
    }
)
PRIORITY_INTERVAL_SECONDS = 15 * 60
NO_STARVING_SECONDS = 6 * 60 * 60

# A turn its platform's stop holds back waits for the stop's end, not its own
# interval, and the boards come back together. Then the ones worth most go
# first, and among them the one longest without a good read, so each day's
# few answers reach different boards. Before 2026-12-11 a held board waited
# its own interval: about 2,950 held turns an hour, and at the stop's end the
# next boards in line (mostly names starting with A) took Workday's few
# answers; one in six went to a board with a matching role (owner, 2026-12-11).


def _lane_of(
    source_type: object,
) -> str:
    """The platform, or shared edge, a source type's boards queue in."""

    value = getattr(
        source_type,
        "value",
        source_type,
    )

    return SHARED_EDGE.get(
        value,
        value,
    )


# How long a cycle waits for the sources it started. Most answer in
# well under a second; one still running after this carries on in the
# background, and the next cycle starts without waiting for it.
CYCLE_BUDGET_SECONDS = 20.0


# While a source is still running, the loop looks in at least this
# often, so what it found is grouped into a pull -- and alerted --
# promptly rather than whenever another source falls due.
IN_FLIGHT_RECHECK_SECONDS = 15.0


# How often the injected maintenance runs -- looking for boards that
# have stopped answering. Their companies are diagnosed again, a few
# requests each, so this is not a sweep of anything.
MAINTENANCE_INTERVAL_SECONDS = 6 * 60 * 60


def _refusal_status(
    exc: BaseException,
) -> int | None:
    """The refusal status behind a failed poll, if a refusal caused it.

    Read off any exception carrying an HTTP response, so an adapter
    that wraps the HTTP error in its own is still recognised.
    """

    current: BaseException | None = exc

    for _ in range(5):
        if current is None:
            return None

        status = getattr(
            getattr(
                current,
                "response",
                None,
            ),
            "status_code",
            None,
        )

        if status in REFUSAL_STATUSES:
            return status

        current = (
            current.__cause__
            or current.__context__
        )

    return None



def _gone_answer(
    exc: BaseException,
) -> str | None:
    """"not_found" or "empty" when a failed poll's board answered that way.

    Read off the exception and what it was raised from, like a refusal.
    """

    current: BaseException | None = exc

    for _ in range(5):
        if current is None:
            return None

        status = getattr(
            getattr(
                current,
                "response",
                None,
            ),
            "status_code",
            None,
        )

        if status in GONE_STATUSES:
            return "not_found"

        if EMPTY_SNAPSHOT_WORDS in str(current):
            return "empty"

        current = (
            current.__cause__
            or current.__context__
        )

    return None


def _held(
    exc: BaseException,
) -> bool:
    """Whether a failed poll was never made because its platform is paused."""

    current: BaseException | None = exc

    for _ in range(5):
        if current is None:
            return False

        if isinstance(
            current,
            PlatformHeld,
        ):
            return True

        current = (
            current.__cause__
            or current.__context__
        )

    return False


class RegistryReloader(Protocol):
    """Returns the current source registry, read fresh."""

    def __call__(
        self,
    ) -> SourceRegistry:
        """Return the registry as it stands now."""


class LastPolledReader(Protocol):
    """Returns when each source last polled successfully.

    Keyed by source type value and source account, the way
    source_states stores them. Injected so this module keeps no
    database import.
    """

    def __call__(
        self,
    ) -> Mapping[
        tuple[str, str],
        datetime,
    ]:
        """Return the last successful poll of every source known."""


class MonotonicClock(Protocol):
    """Monotonic scheduler clock."""

    def __call__(self) -> float:
        """Return monotonic seconds."""


class Sleeper(Protocol):
    """Scheduler sleep operation."""

    def __call__(
        self,
        seconds: float,
    ) -> None:
        """Sleep for the requested duration."""


class CycleRecorder(Protocol):
    """Called once per cycle to record what it discovered.

    Injected so the runtime stays free of database knowledge: it can be
    tested without a database, and what a cycle *means* for presentation
    stays out of the scheduling loop.
    """

    def __call__(
        self,
        *,
        started_at: datetime,
        checks_since: Callable[
            [datetime],
            tuple[int, int],
        ],
        activity_since: Callable[
            [datetime],
            "CheckActivity",
        ],
    ) -> None:
        """Record the discoveries made during one cycle.

        ``checks_since(moment)`` answers how many distinct boards were
        read since then, and how many postings they held.
        ``activity_since(moment)`` adds the attempts and failures.
        """


class SourcePoller(Protocol):
    """Application operation that processes one configured source."""

    def __call__(
        self,
        source: SourceDefinition,
    ) -> SourcePollResult:
        """Process exactly one source poll."""


@dataclass(
    frozen=True,
    slots=True,
)
class SourcePollSuccess:
    """Successful scheduler execution for one source."""

    source: SourceDefinition

    result: SourcePollResult

    duration_seconds: float


@dataclass(
    frozen=True,
    slots=True,
)
class SourcePollFailure:
    """Failed scheduler execution for one source."""

    source: SourceDefinition

    error_type: str

    error_message: str

    duration_seconds: float


@dataclass(
    frozen=True,
    slots=True,
)
class CheckActivity:
    """What the scheduler attempted since a moment, by board.

    sources_attempted: distinct boards with any finished attempt.
    poll_attempts: finished attempts, so a board read three times is 3.
    succeeded: distinct boards with a successful read.
    failed: distinct boards with a failed or refused attempt. A board
    that failed and then succeeded counts in both, so succeeded plus
    failed can exceed sources_attempted.
    failed_new: of those, boards that were reading fine when they failed
    (NEW_FAILURE_WITHIN) and not held by their platform's pause: what makes
    a pull "Partial".
    postings: postings held by the succeeded boards, each at its latest
    read.
    """

    sources_attempted: int

    poll_attempts: int

    succeeded: int

    failed: int

    failed_new: int

    postings: int


# How far back attempt times are kept in memory. A pull is fifteen
# minutes and is recorded every cycle, so an hour is ample.
ATTEMPT_MEMORY = timedelta(
    hours=1,
)


@dataclass(
    frozen=True,
    slots=True,
)
class SchedulerCycleResult:
    """Summary of one scheduler due-source scan."""

    succeeded: tuple[
        SourcePollSuccess,
        ...,
    ]

    failed: tuple[
        SourcePollFailure,
        ...,
    ]

    # Sources started by this cycle or an earlier one and not yet
    # finished; they carry on in the background.
    still_running: int = 0

    # Boards due and not yet started when the cycle ended: the line
    # waiting for a free worker or for their platform's turn.
    waiting: int = 0

    @property
    def succeeded_count(
        self,
    ) -> int:
        """Return successful source count."""

        return len(
            self.succeeded
        )

    @property
    def failed_count(
        self,
    ) -> int:
        """Return failed source count."""

        return len(
            self.failed
        )

    @property
    def attempted_count(
        self,
    ) -> int:
        """Return total attempted source count."""

        return (
            self.succeeded_count
            + self.failed_count
        )


class _Turns:
    """The polls one call of run_due_sources started, and what came of them.

    A single run (--once) names the boards it must poll before it may
    return, its batch, and waits until every one has finished, however
    many turns that takes. ``batch`` shrinks as boards start, guarded by
    the runtime's _due_lock; what has not finished is kept apart. The
    continuous loop names none: a worker that finishes takes the next
    due board on the loop's behalf, and those background polls record
    nothing here.
    """

    def __init__(
        self,
        *,
        batch: set[tuple[object, str]] | None,
        record: bool = True,
    ) -> None:
        self.batch = batch

        self.record = record

        self.lock = threading.Lock()

        self.successes: list[
            SourcePollSuccess
        ] = []

        self.failures: list[
            SourcePollFailure
        ] = []

        self._remaining = set(
            batch or ()
        )

        self.finished = threading.Event()

        if not self._remaining:
            self.finished.set()

    def succeeded(
        self,
        success: SourcePollSuccess,
    ) -> None:
        if self.record:
            with self.lock:
                self.successes.append(
                    success
                )

    def failed(
        self,
        failure: SourcePollFailure,
    ) -> None:
        if self.record:
            with self.lock:
                self.failures.append(
                    failure
                )

    def done_with(
        self,
        identity: tuple[object, str],
    ) -> None:
        if self.batch is None:
            return

        with self.lock:
            self._remaining.discard(
                identity
            )

            if not self._remaining:
                self.finished.set()

    def result(
        self,
        still_running: int,
        waiting: int = 0,
    ) -> "SchedulerCycleResult":
        with self.lock:
            return SchedulerCycleResult(
                succeeded=tuple(
                    self.successes
                ),
                failed=tuple(
                    self.failures
                ),
                still_running=still_running,
                waiting=waiting,
            )


class SchedulerRuntime:
    """Sequential failure-isolated scheduler for configured ACE sources.

    Every enabled source owns an independent next-due timestamp.

    Poll intervals are measured from completion of the previous attempt.
    This prevents overlapping execution when a provider or database poll
    itself takes significant time.
    """

    def __init__(
        self,
        *,
        registry: SourceRegistry,
        poller: SourcePoller,
        clock: MonotonicClock = (
            time.monotonic
        ),
        sleeper: Sleeper = (
            time.sleep
        ),
        logger: logging.Logger = LOGGER,
        concurrency: int = (
            DEFAULT_CONCURRENCY
        ),
        cycle_recorder: (
            CycleRecorder | None
        ) = None,
        reload_registry: (
            RegistryReloader | None
        ) = None,
        alert_sender: (
            Callable[[], None] | None
        ) = None,
        last_polled: (
            LastPolledReader | None
        ) = None,
        wall_clock: Callable[
            [],
            datetime,
        ] = (
            lambda: datetime.now(
                timezone.utc
            )
        ),
        maintenance: (
            Callable[[], None] | None
        ) = None,
        maintenance_interval_seconds: float = (
            MAINTENANCE_INTERVAL_SECONDS
        ),
        cycle_budget_seconds: float = (
            CYCLE_BUDGET_SECONDS
        ),
        platform_limits: (
            Mapping[str, int] | None
        ) = None,
        holds: (
            Mapping[str, PlatformHold] | None
        ) = None,
    ) -> None:
        self._sources = (
            registry.enabled_sources
        )

        # Each paused platform's hold, so readers outside these turns (the
        # feed-link sweep, the lead check, the employer-page check) wait for
        # the pause too (scheduling/holds.py). None in tests.
        self._holds = dict(
            holds or {}
        )

        # Lanes with a limit on boards read at once: every shared edge at
        # one, then each slow platform's own.
        self._limits: dict[str, int] = {
            edge: 1
            for edge in SHARED_EDGE.values()
        }

        for lane, limit in (
            PLATFORM_LIMITS
            if platform_limits is None
            else platform_limits
        ).items():
            self._limits[
                _lane_of(lane)
            ] = max(
                1,
                int(limit),
            )

        # Polls started by a worker that finished, on the continuous
        # loop's behalf. They are counted where the loop counts every
        # poll (activity_since), not in any one cycle's result.
        self._background = _Turns(
            batch=None,
            record=False,
        )

        # Re-read the source list between cycles, so a source
        # registered while the scheduler is running is polled without
        # anyone restarting it.
        #
        # The registry used to be a snapshot taken at startup. That was
        # invisible until a source was added from the interface and
        # nothing happened for hours: the row was there, the board was
        # reachable, and it looked like a bug.
        self._reload_registry = (
            reload_registry
        )

        # Injected rather than reached for, so this module keeps no
        # database import and an alert failure stays the caller's
        # problem rather than the scheduler's.
        self._alert_sender = alert_sender

        self._poller = poller
        self._clock = clock
        self._sleeper = sleeper
        self._logger = logger

        self._concurrency = max(
            1,
            concurrency,
        )

        self._cycle_recorder = (
            cycle_recorder
        )

        # next-due times are read and written from worker threads.
        self._due_lock = threading.Lock()

        self._next_due_at: dict[
            tuple[
                object,
                str,
            ],
            float,
        ] = {
            source.identity: 0.0
            for source in self._sources
        }

        # Consecutive refusals per source; cleared by a success.
        self._refusals: dict[
            tuple[
                object,
                str,
            ],
            int,
        ] = {}

        # A paused platform: recent refusals, the pause's end, and how
        # many pauses in a row (LANE_PAUSES).
        self._lane_refused_at: dict[
            str,
            list[float],
        ] = {}

        self._lane_paused_until: dict[
            str,
            float,
        ] = {}

        self._lane_pauses: dict[
            str,
            int,
        ] = {}

        # When each paused platform last answered a read.
        self._lane_answered_at: dict[
            str,
            float,
        ] = {}

        self._maintenance = maintenance

        self._maintenance_interval = (
            maintenance_interval_seconds
        )

        self._maintenance_due_at = 0.0

        self._maintenance_thread: (
            threading.Thread | None
        ) = None

        self._cycle_budget = (
            cycle_budget_seconds
        )

        # Sources started and not yet finished. Guarded by _due_lock.
        self._in_flight: set[
            tuple[
                object,
                str,
            ]
        ] = set()

        # Earliest start of any poll finished since discoveries were
        # last grouped. Guarded by _due_lock.
        self._unrecorded_since: (
            datetime | None
        ) = None

        self._pool: (
            ThreadPoolExecutor | None
        ) = None

        self._wall_clock = wall_clock

        # Each board's latest successful read: when, and how many
        # postings it held. What a pull reports as checked, alongside
        # what was new. Guarded by _due_lock.
        self._last_checked: dict[
            tuple[
                object,
                str,
            ],
            tuple[datetime, int],
        ] = {}

        # Every finished attempt, failed ones included, so a pull can
        # say how many boards it tried and how many failed, not only how
        # many answered. Guarded by _due_lock; pruned to ATTEMPT_MEMORY.
        self._attempt_times: deque[
            datetime
        ] = deque()

        self._last_attempted: dict[
            tuple[
                object,
                str,
            ],
            datetime,
        ] = {}

        self._last_failed: dict[
            tuple[
                object,
                str,
            ],
            datetime,
        ] = {}

        # Boards that failed while reading fine (NEW_FAILURE_WITHIN): what a
        # pull counts as "Partial".
        self._last_failed_new: dict[
            tuple[
                object,
                str,
            ],
            datetime,
        ] = {}

        # Each board's last good read, from source_states at start and then
        # from this process's own reads; and when a board with no known good
        # read first failed here. Together they say how long a board has
        # failed (GONE_SLOW_AFTER, NEW_FAILURE_WITHIN).
        self._last_good: dict[
            tuple[
                object,
                str,
            ],
            datetime,
        ] = {}

        self._failing_since: dict[
            tuple[
                object,
                str,
            ],
            datetime,
        ] = {}

        # Each board's last failure in this process, a platform's own pause
        # left out: a board that failed within the day before is already
        # known to fail, so a failure marks a pull "Partial" only after a
        # clean day (owner, 2026-12-04).
        self._last_failure_at: dict[
            tuple[
                object,
                str,
            ],
            datetime,
        ] = {}

        # The wait each board was given after its last attempt, and the
        # boards whose last turn was held by their platform's stop: the pace
        # ACE really asks of each board (pace_summary).
        self._last_delay: dict[
            tuple[
                object,
                str,
            ],
            float,
        ] = {}

        self._held_last: set[
            tuple[
                object,
                str,
            ]
        ] = set()

        self._resume_schedule(
            last_polled,
            wall_clock,
        )

    def _resume_schedule(
        self,
        last_polled: (
            LastPolledReader | None
        ),
        wall_clock: Callable[
            [],
            datetime,
        ],
    ) -> None:
        """Start each source where its last successful poll left it.

        Every source used to be due the moment the scheduler started,
        so each deploy re-polled all of them at once. Three restarts in
        twenty minutes swept every Eightfold board in full three times,
        and Eightfold then refused ACE on every tenant. A source polled
        three minutes before a restart is not stale: it waits out the
        rest of its interval. One the machine slept through is overdue
        and goes in the first cycle, as before.
        """

        if last_polled is None:
            return

        try:
            polled = last_polled()

            now = wall_clock()

        except Exception:
            # Not knowing means overdue: the old behaviour, which costs
            # a burst but never a gap.
            self._logger.exception(
                "scheduler_last_polled_unavailable"
            )

            return

        clock_now = self._clock()

        waiting = 0

        with self._due_lock:
            for source in self._sources:
                polled_at = polled.get(
                    (
                        source.source_type.value,
                        source.source_account,
                    )
                )

                if polled_at is None:
                    continue

                if polled_at.tzinfo is None:
                    polled_at = polled_at.replace(
                        tzinfo=timezone.utc,
                    )

                self._last_good[
                    source.identity
                ] = polled_at

                interval = (
                    source.poll_interval_seconds
                )

                # A poll stamped in the future -- a clock that moved --
                # waits one interval, never longer.
                remaining = min(
                    interval,
                    interval
                    - (
                        now - polled_at
                    ).total_seconds(),
                )

                if remaining <= 0:
                    continue

                self._next_due_at[
                    source.identity
                ] = (
                    clock_now
                    + remaining
                )

                waiting += 1

        self._logger.info(
            (
                "scheduler_schedule_resumed "
                "due_now=%d waiting=%d"
            ),
            len(self._sources) - waiting,
            waiting,
        )

    def _start_due_maintenance(
        self,
    ) -> None:
        """Start the maintenance in the background, if it is due.

        In the background because it reads other people's websites,
        and one slow site must not hold back the five-minute sources
        behind it. Never two at once.
        """

        if self._maintenance is None:
            return

        now = self._clock()

        if now < self._maintenance_due_at:
            return

        if (
            self._maintenance_thread is not None
            and self._maintenance_thread.is_alive()
        ):
            return

        self._maintenance_due_at = (
            now
            + self._maintenance_interval
        )

        maintenance = self._maintenance

        def run() -> None:
            try:
                maintenance()

            except Exception:
                self._logger.exception(
                    "scheduler_maintenance_failed"
                )

        self._maintenance_thread = threading.Thread(
            target=run,
            name="ace-maintenance",
            daemon=True,
        )

        self._maintenance_thread.start()

    def _send_due_alerts(
        self,
    ) -> None:
        """Email any pull that has finished and not been alerted.

        Called every cycle, which sounds expensive and is not: the
        query asks for pulls with no `notified_at`, which is almost
        always empty, and a pull is only ever consumed once.

        Wrapped the same way as the source reload: a mail provider
        being down, or the database hiccuping, must not stop ACE
        polling. The jobs are in the queue either way; an alert is a
        nudge, and losing a nudge is survivable in a way that losing
        the scheduler is not.
        """

        if self._alert_sender is None:
            return

        try:
            self._alert_sender()
        except Exception:
            self._logger.exception(
                "scheduler_alerts_failed",
            )

    def _refresh_sources(
        self,
    ) -> None:
        """Pick up sources registered since the last cycle.

        A source that is already known keeps its next-due time, so a
        reload never resets the schedule and never causes a burst of
        re-polling. A source that has gone is dropped.
        """

        if self._reload_registry is None:
            return

        try:
            sources = (
                self._reload_registry()
                .enabled_sources
            )
        except Exception:
            # A database hiccup must not stop the scheduler; it keeps
            # the list it already has and tries again next cycle.
            self._logger.exception(
                "scheduler_registry_reload_failed"
            )

            return

        current = {
            source.identity: source
            for source in self._sources
        }

        added = [
            source
            for source in sources
            if source.identity not in current
        ]

        removed = set(
            current
        ) - {
            source.identity
            for source in sources
        }

        # An edit to a source already known changes no identity: a
        # corrected company name, a changed poll interval, a fixed
        # host. Comparing only identities meant the scheduler kept
        # running on whichever definition it happened to read first,
        # for as long as the process lived.
        #
        # That is how 793 Visa postings kept being written under the
        # employer name "myworkdayjobs" after the name had been
        # corrected in the catalog: every poll re-applied the stale
        # definition, so fixing the rows by hand did not hold either.
        changed = [
            source
            for source in sources
            if source.identity in current
            and source != current[source.identity]
        ]

        if (
            not added
            and not removed
            and not changed
        ):
            return

        self._sources = sources

        with self._due_lock:
            for source in added:
                self._next_due_at[
                    source.identity
                ] = 0.0

            # A new interval counts from the last poll, not the next
            # one already booked. Amazon, moved from daily to fifteen
            # minutes, would otherwise have waited out the rest of its
            # day first. A longer interval leaves the booking alone.
            for source in changed:
                previous = current[
                    source.identity
                ]

                due_at = self._next_due_at.get(
                    source.identity
                )

                if (
                    due_at is None
                    or source.poll_interval_seconds
                    >= previous.poll_interval_seconds
                ):
                    continue

                self._next_due_at[
                    source.identity
                ] = min(
                    due_at,
                    due_at
                    - previous.poll_interval_seconds
                    + source.poll_interval_seconds,
                )

            for identity in removed:
                self._next_due_at.pop(
                    identity,
                    None,
                )

        self._logger.info(
            (
                "scheduler_sources_reloaded "
                "added=%d removed=%d changed=%d "
                "total=%d"
            ),
            len(added),
            len(removed),
            len(changed),
            len(sources),
        )

    @property
    def source_count(
        self,
    ) -> int:
        """Return enabled scheduler source count."""

        return len(
            self._sources
        )

    def run_due_sources(
        self,
        *,
        now: float | None = None,
        budget_seconds: float | None = None,
    ) -> SchedulerCycleResult:
        """Poll every source currently due.

        One source failure is captured and logged without preventing
        later due sources from executing.

        With no budget, waits for every source due when it was called --
        what a single run (--once) needs, since the process exits after
        it.

        With a budget, waits that long and no longer. A source still
        running carries on in the background, finishes and reschedules
        itself, and is not started again until it has. This is what
        the continuous loop uses, because waiting for the slowest
        source meant every other source waited too: Accenture's poll
        takes six minutes every fifteen, and for those six minutes the
        five-minute sources -- the ones that exist to catch a posting
        early -- were not polled at all.

        Boards take fair turns. One starts only when a worker is free,
        the board due longest goes first, and a platform at its limit
        (PLATFORM_LIMITS; one board at a time behind a shared edge)
        waits while other boards go ahead. Every due board used to be
        handed to the pool at once, so a quick board queued behind
        whatever slow ones were handed over before it. A worker that
        finishes takes the next due board straight away, rather than
        sitting idle until the next cycle.
        """

        cycle_time = (
            self._clock()
            if now is None
            else now
        )

        if (
            self._concurrency == 1
            and budget_seconds is None
        ):
            return self._run_in_turn(
                cycle_time
            )

        with self._due_lock:
            still_running_before = len(
                self._in_flight
            )

            batch = (
                None
                if budget_seconds is not None
                else {
                    source.identity
                    for source in self._due_sources(
                        cycle_time
                    )
                }
            )

        turns = _Turns(
            batch=batch,
        )

        cycle_started_at = datetime.now(
            timezone.utc
        )

        futures = self._start_turns(
            turns,
            now=cycle_time,
        )

        if not futures:
            # A poll that finished in the background since the last
            # cycle still has what it found grouped into a pull.
            self._record_cycle(
                None
            )

            with self._due_lock:
                waiting = len(
                    self._due_sources(
                        self._clock()
                    )
                )

            return SchedulerCycleResult(
                succeeded=(),
                failed=(),
                still_running=(
                    still_running_before
                ),
                waiting=waiting,
            )

        if budget_seconds is None:
            turns.finished.wait()

        else:
            wait(
                futures,
                timeout=budget_seconds,
            )

        with self._due_lock:
            still_running = len(
                self._in_flight
            )

            waiting = len(
                self._due_sources(
                    self._clock()
                )
            )

        self._record_cycle(
            cycle_started_at
        )

        return turns.result(
            still_running,
            waiting,
        )

    def _run_in_turn(
        self,
        cycle_time: float,
    ) -> SchedulerCycleResult:
        """One worker and no budget: every due board, one after another.

        As before fair turns, a shared edge gives one board per call.
        """

        with self._due_lock:
            edges: set[str] = set()

            due_sources = []

            for source in self._due_sources(
                cycle_time
            ):
                lane = _lane_of(
                    source.source_type
                )

                if lane in SHARED_EDGE.values():
                    if lane in edges:
                        continue

                    edges.add(
                        lane
                    )

                due_sources.append(
                    source
                )

            for source in due_sources:
                self._in_flight.add(
                    source.identity
                )

        if not due_sources:
            self._record_cycle(
                None
            )

            return SchedulerCycleResult(
                succeeded=(),
                failed=(),
            )

        cycle_started_at = datetime.now(
            timezone.utc
        )

        turns = _Turns(
            batch=None,
        )

        for source in due_sources:
            self._poll_one(
                source,
                turns,
                take_next=False,
            )

        self._record_cycle(
            cycle_started_at
        )

        return turns.result(
            0
        )

    def _paused_lanes(
        self,
        now: float,
    ) -> set[str]:
        """Platforms paused after refusals. Caller holds _due_lock."""

        return {
            lane
            for lane, until in (
                self._lane_paused_until.items()
            )
            if until > now
        }

    def _note_lane_refusal(
        self,
        lane: str,
        now: float,
    ) -> float | None:
        """Count a refusal; pause the platform when enough come together.

        Returns the new pause in seconds, or None. Caller holds _due_lock.
        """

        if lane not in LANE_PAUSES:
            return None

        if self._lane_paused_until.get(lane, 0.0) > now:
            return None

        recent = [
            moment
            for moment in self._lane_refused_at.get(
                lane,
                [],
            )
            if now - moment
            <= LANE_REFUSAL_WINDOW_SECONDS
        ]

        recent.append(
            now
        )

        answered = (
            now
            - self._lane_answered_at.get(
                lane,
                float("-inf"),
            )
            <= LANE_REFUSAL_WINDOW_SECONDS
        )

        if (
            len(recent) < LANE_REFUSALS_TO_PAUSE
            or answered
        ):
            self._lane_refused_at[
                lane
            ] = recent

            return None

        pauses = self._lane_pauses.get(
            lane,
            0,
        )

        seconds = min(
            LANE_PAUSE_FIRST_SECONDS
            * 2**pauses,
            LANE_PAUSE_CAP_SECONDS,
        )

        self._lane_pauses[
            lane
        ] = pauses + 1

        self._lane_paused_until[
            lane
        ] = now + seconds

        self._lane_refused_at[
            lane
        ] = []

        hold = self._holds.get(
            lane
        )

        if hold is not None:
            hold.hold(
                seconds
            )

        return seconds

    def _due_sources(
        self,
        now: float,
        *,
        within: set[tuple[object, str]] | None = None,
    ) -> list[SourceDefinition]:
        """Sources not running and due, the one due longest first.

        ``within`` limits the choice to a single run's batch, which was
        due when that run began. Caller holds _due_lock.
        """

        due = []

        for order, source in enumerate(
            self._sources
        ):
            identity = source.identity

            if identity in self._in_flight:
                continue

            # Absent only for a source registered a moment ago, before
            # the reload has booked it.
            due_at = self._next_due_at.get(
                identity
            )

            if due_at is None:
                continue

            if within is None:
                if due_at > now:
                    continue

            elif identity not in within:
                continue

            priority_lane = (
                _lane_of(
                    source.source_type
                )
                in PRIORITY_LANES
            )

            later = (
                priority_lane
                and source.poll_interval_seconds
                > PRIORITY_INTERVAL_SECONDS
                and now - due_at
                < NO_STARVING_SECONDS
            )

            # Back from its platform's stop: longest without a good read
            # first. Otherwise the one due longest first.
            if (
                priority_lane
                and identity
                in self._held_last
            ):
                last_good = self._last_good.get(
                    identity
                )

                line = (
                    0,
                    (
                        -math.inf
                        if last_good is None
                        else last_good.timestamp()
                    ),
                )

            else:
                line = (
                    1,
                    due_at,
                )

            due.append(
                (
                    later,
                    line,
                    order,
                    source,
                )
            )

        due.sort(
            key=lambda item: (
                item[0],
                item[1],
                item[2],
            )
        )

        return [
            source
            for _later, _line, _order, source in due
        ]

    def _lane_counts(
        self,
    ) -> Counter[str]:
        """Boards running now in each lane. Caller holds _due_lock."""

        return Counter(
            _lane_of(
                identity[0]
            )
            for identity in self._in_flight
        )

    def _full_lanes(
        self,
    ) -> set[str]:
        """Lanes at their limit. Caller holds _due_lock."""

        return {
            lane
            for lane, running in (
                self._lane_counts().items()
            )
            if lane in self._limits
            and running >= self._limits[lane]
        }

    def _claim_turns(
        self,
        turns: _Turns,
        *,
        now: float,
    ) -> list[SourceDefinition]:
        """Due boards to start now: as many as workers are free.

        The one due longest goes first; a lane at its limit is passed
        over, so the boards behind it are not. Caller holds _due_lock.
        """

        free = self._concurrency - len(
            self._in_flight
        )

        if free <= 0:
            return []

        running = self._lane_counts()

        paused = self._paused_lanes(
            now
        )

        chosen = []

        for source in self._due_sources(
            now,
            within=turns.batch,
        ):
            lane = _lane_of(
                source.source_type
            )

            # Still due, and first in line when the pause ends. A single
            # run leaves it to the next run rather than wait the pause out.
            if lane in paused:
                if turns.batch is not None:
                    turns.batch.discard(
                        source.identity
                    )

                    turns.done_with(
                        source.identity
                    )

                continue

            limit = self._limits.get(
                lane
            )

            if limit is not None:
                if running[lane] >= limit:
                    continue

                running[lane] += 1

            self._in_flight.add(
                source.identity
            )

            # A single run polls each board of its batch once: what is
            # left of the batch is only what has not started.
            if turns.batch is not None:
                turns.batch.discard(
                    source.identity
                )

            chosen.append(
                source
            )

            if len(chosen) >= free:
                break

        return chosen

    def _start_turns(
        self,
        turns: _Turns,
        *,
        now: float | None = None,
    ) -> list:
        """Start every due board a free worker can take."""

        with self._due_lock:
            chosen = self._claim_turns(
                turns,
                now=(
                    self._clock()
                    if now is None
                    else now
                ),
            )

        futures = []

        for index, source in enumerate(
            chosen
        ):
            try:
                future = self._worker_pool().submit(
                    self._poll_one,
                    source,
                    turns,
                )

            except Exception:
                # A board claimed and never started would look
                # "running" for ever, so it would never be polled again.
                with self._due_lock:
                    for unstarted in chosen[index:]:
                        self._in_flight.discard(
                            unstarted.identity
                        )

                raise

            future.add_done_callback(
                self._report_crash
            )

            futures.append(
                future
            )

        return futures

    def _report_crash(
        self,
        future,
    ) -> None:
        if future.cancelled():
            return

        crash = future.exception()

        if crash is not None:
            self._logger.error(
                "scheduler_worker_crashed",
                exc_info=crash,
            )

    def _poll_one(
        self,
        source: SourceDefinition,
        turns: _Turns,
        *,
        take_next: bool = True,
    ) -> None:
        """Poll one source, isolated from every other source.

        However it ends, it reschedules itself and leaves the in-flight
        set: a source stuck as "running" would never be polled again,
        which is worse than any single failed poll. Then its worker
        takes the next due board.
        """

        started_at = self._clock()

        started_wall = datetime.now(
            timezone.utc
        )

        delay = (
            source.poll_interval_seconds
        )

        # A held turn's next turn: its platform's stop's end, the same moment
        # for every board the stop held (whole seconds), so they come back
        # together and take turns by worth (_due_sources).
        resume_at: float | None = None

        succeeded = False

        new_failure = False

        held = False

        try:
            self._logger.info(
                (
                    "source_poll_started "
                    "source_type=%s "
                    "source_account=%s "
                    "company=%r"
                ),
                source.source_type.value,
                source.source_account,
                source.company_name,
            )

            try:
                result = self._poller(
                    source
                )

            except Exception as exc:
                finished_at = self._clock()

                duration_seconds = max(
                    0.0,
                    finished_at - started_at,
                )

                refused_with = _refusal_status(
                    exc
                )

                lane_pause = None

                if refused_with is not None:
                    lane = _lane_of(
                        source.source_type
                    )

                    with self._due_lock:
                        refusals = (
                            self._refusals.get(
                                source.identity,
                                0,
                            )
                            + 1
                        )

                        self._refusals[
                            source.identity
                        ] = refusals

                        lane_pause = self._note_lane_refusal(
                            lane,
                            finished_at,
                        )

                    # Never sooner than the source's own interval,
                    # even where that is longer than the cap.
                    delay = max(
                        delay,
                        min(
                            delay
                            * 2**refusals,
                            (
                                LANE_BOARD_BACKOFF_CAP_SECONDS
                                if lane in LANE_PAUSES
                                else REFUSAL_BACKOFF_CAP_SECONDS
                            ),
                        ),
                    )

                    if lane_pause is not None:
                        self._logger.warning(
                            (
                                "platform_paused "
                                "platform=%s "
                                "seconds=%d "
                                "after_refusals=%d"
                            ),
                            lane,
                            lane_pause,
                            LANE_REFUSALS_TO_PAUSE,
                        )

                failed_wall = self._wall_clock()

                held = _held(exc)

                if held:
                    hold = self._holds.get(
                        _lane_of(
                            source.source_type
                        )
                    )

                    remaining = (
                        0.0
                        if hold is None
                        else hold.remaining()
                    )

                    if remaining > 0:
                        resume_at = float(
                            math.ceil(
                                self._clock()
                                + remaining
                            )
                        )

                        delay = remaining

                with self._due_lock:
                    failing_since = self._failing_since.setdefault(
                        source.identity,
                        failed_wall,
                    )

                    last_good = self._last_good.get(
                        source.identity
                    )

                    failed_before = self._last_failure_at.get(
                        source.identity
                    )

                    if not held:
                        self._last_failure_at[
                            source.identity
                        ] = failed_wall

                failing_for = failed_wall - (
                    last_good
                    or failing_since
                )

                # A board gone for a day is asked every six hours, after a
                # week once a day; a refusal keeps its own backoff above.
                if (
                    refused_with is None
                    and _gone_answer(exc) is not None
                    and failing_for >= GONE_SLOW_AFTER
                ):
                    delay = max(
                        delay,
                        (
                            GONE_DAILY_SECONDS
                            if failing_for >= GONE_DAILY_AFTER
                            else GONE_SLOW_SECONDS
                        ),
                    )

                # "Too many requests" is a pace answer the backoff above
                # already handles, not a board breaking: Workable answers it
                # to most reads and lets a board through now and then, which
                # kept every pull "Partial" after the first release (Chat 9).
                # A board that already failed within the day before keeps
                # failing now and then (an empty answer between good reads):
                # it is listed on Coverage, and marks a pull only at its first
                # failure after a clean day (owner, 2026-12-04; before, a
                # dozen such boards made every pull "Partial").
                new_failure = (
                    failing_for < NEW_FAILURE_WITHIN
                    and not held
                    and refused_with != 429
                    and (
                        failed_before is None
                        or failed_wall - failed_before
                        >= NEW_FAILURE_WITHIN
                    )
                )

                turns.failed(
                    SourcePollFailure(
                        source=source,
                        error_type=(
                            type(exc).__name__
                        ),
                        error_message=str(
                            exc
                        ),
                        duration_seconds=(
                            duration_seconds
                        ),
                    )
                )

                if refused_with is not None:
                    # Expected, and its cause is in the status: a
                    # traceback per refusal would bury the log.
                    self._logger.warning(
                        (
                            "source_poll_refused "
                            "source_type=%s "
                            "source_account=%s "
                            "company=%r "
                            "status=%d "
                            "refusals=%d "
                            "duration_seconds=%.3f "
                            "next_poll_seconds=%d"
                        ),
                        source.source_type.value,
                        source.source_account,
                        source.company_name,
                        refused_with,
                        refusals,
                        duration_seconds,
                        delay,
                    )

                    return

                if held:
                    # No request was made, so no traceback: one line. Before
                    # 2026-12-11 each held turn logged one, 13 MB an hour.
                    self._logger.info(
                        (
                            "source_poll_held "
                            "source_type=%s "
                            "source_account=%s "
                            "company=%r "
                            "next_poll_seconds=%d"
                        ),
                        source.source_type.value,
                        source.source_account,
                        source.company_name,
                        delay,
                    )

                    return

                self._logger.exception(
                    (
                        "source_poll_failed "
                        "source_type=%s "
                        "source_account=%s "
                        "company=%r "
                        "duration_seconds=%.3f "
                        "next_poll_seconds=%d"
                    ),
                    source.source_type.value,
                    source.source_account,
                    source.company_name,
                    duration_seconds,
                    delay,
                )

                return

            finished_at = self._clock()

            duration_seconds = max(
                0.0,
                finished_at - started_at,
            )

            lane = _lane_of(
                source.source_type
            )

            big = BIG_BOARD_CADENCE.get(
                lane
            )

            if big is not None and (
                int(
                    getattr(
                        result,
                        "fetched_count",
                        0,
                    )
                    or 0
                )
                >= big[0]
            ):
                delay = max(
                    delay,
                    big[1],
                )

            with self._due_lock:
                self._refusals.pop(
                    source.identity,
                    None,
                )

                self._last_good[
                    source.identity
                ] = self._wall_clock()

                self._failing_since.pop(
                    source.identity,
                    None,
                )

                if lane in LANE_PAUSES:
                    self._lane_answered_at[
                        lane
                    ] = finished_at

                # The platform answers again: the next pause, if any,
                # starts short.
                if self._lane_paused_until.get(
                    lane,
                    0.0,
                ) <= finished_at:
                    self._lane_pauses.pop(
                        lane,
                        None,
                    )

                self._last_checked[
                    source.identity
                ] = (
                    self._wall_clock(),
                    int(
                        getattr(
                            result,
                            "checked_count",
                            getattr(
                                result,
                                "fetched_count",
                                0,
                            ),
                        )
                        or 0
                    ),
                )

            succeeded = True

            turns.succeeded(
                SourcePollSuccess(
                    source=source,
                    result=result,
                    duration_seconds=(
                        duration_seconds
                    ),
                )
            )

            self._logger.info(
                (
                    "source_poll_succeeded "
                    "source_type=%s "
                    "source_account=%s "
                    "company=%r "
                    "fetched=%d "
                    "evaluated=%d "
                    "alert_candidates=%d "
                    "stale_suppressed=%d "
                    "duration_seconds=%.3f "
                    "next_poll_seconds=%d"
                ),
                source.source_type.value,
                source.source_account,
                source.company_name,
                result.fetched_count,
                result.evaluated_count,
                result.alert_candidate_count,
                result.stale_suppressed_count,
                duration_seconds,
                delay,
            )

        finally:
            with self._due_lock:
                # Absent only if the source was removed while it
                # ran. Putting it back would leave a due time no
                # source owns -- always in the past, so the loop
                # would wake for it forever.
                if (
                    source.identity
                    in self._next_due_at
                ):
                    self._next_due_at[
                        source.identity
                    ] = (
                        resume_at
                        if resume_at is not None
                        else self._clock()
                        + delay
                    )

                self._in_flight.discard(
                    source.identity
                )

                self._last_delay[
                    source.identity
                ] = float(
                    delay
                )

                if held:
                    self._held_last.add(
                        source.identity
                    )

                else:
                    self._held_last.discard(
                        source.identity
                    )

                self._note_attempt(
                    source.identity,
                    succeeded=succeeded,
                    new_failure=new_failure,
                    held=held,
                )

                # What it found is grouped into a pull from the
                # time it started, which may be several cycles ago.
                if (
                    self._unrecorded_since is None
                    or started_wall
                    < self._unrecorded_since
                ):
                    self._unrecorded_since = (
                        started_wall
                    )

            if take_next:
                try:
                    self._start_turns(
                        turns
                        if turns.batch is not None
                        else self._background
                    )

                except Exception:
                    self._logger.exception(
                        "scheduler_next_turn_failed"
                    )

            turns.done_with(
                source.identity
            )

    def _worker_pool(
        self,
    ) -> ThreadPoolExecutor:
        """The pool every poll runs on, kept for the life of the loop.

        One pool rather than one per cycle, because a cycle no longer
        waits for its sources to finish: a poll outlives the cycle that
        started it.
        """

        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=self._concurrency,
                thread_name_prefix="ace-poll",
            )

        return self._pool

    def _record_cycle(
        self,
        cycle_started_at: datetime | None,
    ) -> None:
        """Group what was discovered into a pull.

        From the earliest start of any poll that has finished since the
        last time, or this cycle's start if that is earlier -- so a
        poll that began three cycles ago and finished in this one still
        has what it found grouped and alerted.
        """

        if self._cycle_recorder is None:
            return

        with self._due_lock:
            since = self._unrecorded_since

            self._unrecorded_since = None

        if cycle_started_at is not None and (
            since is None
            or cycle_started_at < since
        ):
            since = cycle_started_at

        if since is None:
            return

        try:
            self._cycle_recorder(
                started_at=since,
                checks_since=self.checks_since,
                activity_since=self.activity_since,
            )

        except Exception:
            # Recording is presentation only. Losing it must never
            # fail a cycle that successfully collected jobs.
            self._logger.exception(
                "cycle_recording_failed"
            )

    def _note_attempt(
        self,
        identity: tuple[object, str],
        *,
        succeeded: bool,
        new_failure: bool = False,
        held: bool = False,
    ) -> None:
        """Remember one finished attempt. Caller holds _due_lock.

        A turn its platform's stop held back made no request: it is no
        read, so it is not counted (before 2026-12-04 Workday's stopped
        boards counted about 2,950 "reads" an hour while none was made).
        """

        if held:
            return

        attempted_at = self._wall_clock()

        self._attempt_times.append(
            attempted_at
        )

        self._last_attempted[
            identity
        ] = attempted_at

        if not succeeded:
            self._last_failed[
                identity
            ] = attempted_at

            if new_failure:
                self._last_failed_new[
                    identity
                ] = attempted_at

        horizon = attempted_at - ATTEMPT_MEMORY

        while (
            self._attempt_times
            and self._attempt_times[0] < horizon
        ):
            self._attempt_times.popleft()

    def pace_summary(
        self,
    ) -> dict[str, object]:
        """The reads an hour ACE really asks of its boards, by source type.

        Each board counts at the wait it was given after its last attempt:
        its plan, a gone board's six hours or day, a refused board's backoff.
        A board whose last turn its platform's stop held back asks nothing
        and is counted apart (``held``). A board not yet tried counts at its
        plan. The capacity box compares reads with this (owner, 2026-12-04).
        """

        by_type: dict[str, float] = {}
        held: dict[str, int] = {}
        slowed: dict[str, int] = {}
        boards: dict[str, int] = {}

        with self._due_lock:
            for source in self._sources:
                kind = source.source_type.value

                if source.identity in self._held_last:
                    held[kind] = held.get(kind, 0) + 1
                    continue

                plan = max(
                    float(
                        source.poll_interval_seconds
                        or 0
                    ),
                    1.0,
                )

                wait = max(
                    self._last_delay.get(
                        source.identity,
                        plan,
                    ),
                    1.0,
                )

                boards[kind] = boards.get(kind, 0) + 1
                by_type[kind] = by_type.get(kind, 0.0) + 3600.0 / wait

                if wait > plan:
                    slowed[kind] = slowed.get(kind, 0) + 1

        return {
            "asked_by_type": {
                kind: round(value, 1)
                for kind, value in sorted(by_type.items())
            },
            "boards_by_type": dict(sorted(boards.items())),
            "held_by_type": dict(sorted(held.items())),
            "slowed_by_type": dict(sorted(slowed.items())),
        }

    def activity_since(
        self,
        moment: datetime,
    ) -> CheckActivity:
        """Attempts, failures and successful reads since ``moment``.

        Only what this process saw: after a restart, attempts made
        before it are unknown, which is why a pull never lowers what it
        already recorded.
        """

        if moment.tzinfo is None:
            moment = moment.replace(
                tzinfo=timezone.utc,
            )

        with self._due_lock:
            attempted = sum(
                1
                for when in self._last_attempted.values()
                if when >= moment
            )

            attempts = sum(
                1
                for when in self._attempt_times
                if when >= moment
            )

            failed = sum(
                1
                for when in self._last_failed.values()
                if when >= moment
            )

            failed_new = sum(
                1
                for when in self._last_failed_new.values()
                if when >= moment
            )

        succeeded, postings = self.checks_since(
            moment
        )

        return CheckActivity(
            sources_attempted=attempted,
            poll_attempts=attempts,
            succeeded=succeeded,
            failed=failed,
            failed_new=failed_new,
            postings=postings,
        )

    def checks_since(
        self,
        moment: datetime,
    ) -> tuple[int, int]:
        """Distinct boards read since ``moment``, and postings they held.

        Each board counts once, at its latest read: a five-minute board
        read three times in a quarter hour is one board, not three.
        """

        if moment.tzinfo is None:
            moment = moment.replace(
                tzinfo=timezone.utc,
            )

        with self._due_lock:
            recent = [
                count
                for checked_at, count in (
                    self._last_checked.values()
                )
                if checked_at >= moment
            ]

        return (
            len(recent),
            sum(recent),
        )

    def seconds_until_next_poll(
        self,
        *,
        now: float | None = None,
    ) -> float | None:
        """Return seconds until the loop next has something to do.

        That is the earliest due time among sources not already
        running -- or, while any source is running, no later than
        IN_FLIGHT_RECHECK_SECONDS, so what it finds is grouped and
        alerted promptly rather than whenever another source happens
        to fall due. None only when there are no sources at all.
        """

        if not self._next_due_at:
            return None

        current_time = (
            self._clock()
            if now is None
            else now
        )

        with self._due_lock:
            # Every worker busy: each takes the next due board itself
            # as it finishes, so the loop has nothing to start sooner.
            if len(
                self._in_flight
            ) >= self._concurrency:
                return IN_FLIGHT_RECHECK_SECONDS

            full_lanes = self._full_lanes()

            paused = {
                lane: until
                for lane, until in (
                    self._lane_paused_until.items()
                )
                if until > current_time
            }

            # A board held back behind its edge, or its platform's
            # limit, is due but cannot go yet. Counting it would make
            # the loop wake for it at once, and again, and again, until
            # the lane was free.
            # A paused platform's boards wait for the pause to end.
            waiting = [
                max(
                    due_at,
                    paused.get(
                        _lane_of(
                            identity[0]
                        ),
                        0.0,
                    ),
                )
                for identity, due_at in (
                    self._next_due_at.items()
                )
                if identity
                not in self._in_flight
                and _lane_of(
                    identity[0]
                )
                not in full_lanes
            ]

            running = bool(
                self._in_flight
            )

        if not waiting:
            return IN_FLIGHT_RECHECK_SECONDS

        seconds = max(
            0.0,
            min(
                waiting
            )
            - current_time,
        )

        if running:
            seconds = min(
                seconds,
                IN_FLIGHT_RECHECK_SECONDS,
            )

        return seconds

    def run_forever(
        self,
        *,
        max_cycles: int | None = None,
    ) -> None:
        """Continuously execute scheduled source polls.

        `max_cycles` exists primarily for deterministic smoke tests.
        Production execution normally leaves it as None.
        """

        if (
            max_cycles is not None
            and (
                isinstance(
                    max_cycles,
                    bool,
                )
                or not isinstance(
                    max_cycles,
                    int,
                )
                or max_cycles <= 0
            )
        ):
            raise ValueError(
                (
                    "max_cycles must be "
                    "a positive integer."
                )
            )

        if not self._sources:
            self._logger.warning(
                "scheduler_has_no_enabled_sources"
            )

            return

        cycle_count = 0

        self._logger.info(
            (
                "scheduler_started "
                "enabled_sources=%d"
            ),
            len(
                self._sources
            ),
        )

        while True:
            cycle_result = (
                self.run_due_sources(
                    budget_seconds=(
                        self._cycle_budget
                    ),
                )
            )

            cycle_count += 1

            self._logger.info(
                (
                    "scheduler_cycle_completed "
                    "cycle=%d "
                    "attempted=%d "
                    "succeeded=%d "
                    "failed=%d "
                    "still_running=%d "
                    "waiting=%d"
                ),
                cycle_count,
                cycle_result.attempted_count,
                cycle_result.succeeded_count,
                cycle_result.failed_count,
                cycle_result.still_running,
                cycle_result.waiting,
            )

            if (
                max_cycles is not None
                and cycle_count
                >= max_cycles
            ):
                self._logger.info(
                    (
                        "scheduler_stopped "
                        "reason=max_cycles "
                        "cycles=%d"
                    ),
                    cycle_count,
                )

                return

            # Before the refresh, so a board it registered on an
            # earlier run is picked up here rather than a cycle later.
            self._start_due_maintenance()

            self._refresh_sources()

            self._send_due_alerts()

            sleep_seconds = (
                self.seconds_until_next_poll()
            )

            if sleep_seconds is None:
                self._logger.info(
                    (
                        "scheduler_stopped "
                        "reason=no_enabled_sources"
                    )
                )

                return

            self._logger.info(
                (
                    "scheduler_sleeping "
                    "seconds=%.3f"
                ),
                sleep_seconds,
            )

            # Measured across the sleep, so a machine that suspends
            # mid-sleep is reported rather than leaving an unexplained
            # hole in the activity log.
            #
            # The user asked why there had been no checks for an hour.
            # There was nothing wrong: the laptop had slept, and
            # time.sleep does not advance while it is suspended, so the
            # scheduler simply resumed and finished the remainder. But
            # from the outside that is indistinguishable from a crash,
            # and the healthcheck cannot tell them apart either --
            # it was suspended too, so on waking it saw a fresh poll
            # and reported healthy.
            #
            # CLOCK_MONOTONIC stops while suspended and CLOCK_BOOTTIME
            # does not, so the difference between them is the time
            # spent asleep, and no privileged log is needed to find it.
            before_awake = time.clock_gettime(
                time.CLOCK_MONOTONIC
            )

            before_elapsed = time.clock_gettime(
                time.CLOCK_BOOTTIME
            )

            self._sleeper(
                sleep_seconds
            )

            awake = (
                time.clock_gettime(
                    time.CLOCK_MONOTONIC
                )
                - before_awake
            )

            elapsed = (
                time.clock_gettime(
                    time.CLOCK_BOOTTIME
                )
                - before_elapsed
            )

            suspended = elapsed - awake

            if suspended >= SUSPEND_REPORTING_SECONDS:
                self._logger.warning(
                    (
                        "scheduler_resumed_after_suspend "
                        "suspended_seconds=%.0f "
                        "slept_seconds=%.0f"
                    ),
                    suspended,
                    awake,
                )