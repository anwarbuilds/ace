"""After Workday's stop, its few answers go to the boards worth most (owner, 2026-12-11).

After each day's stop Workday answered only 0 to 7 requests before its next bot check (2026-12-06 to 12-11), and
they went to whichever boards came next in line, mostly names starting with A. A held turn now waits for the stop's
end; there the boards with a matching role go first, the one longest without a good read first, so each day's few
answers reach different boards; for an hour after a stop each board is read by its sitemap, one request. A held turn
logs one line, not a traceback. Every board and company here is fictional.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from types import SimpleNamespace

from backend.app.scheduling.dispatcher import WORKDAY_FULL_AFTER_STOP, WORKDAY_FULL_READ_EVERY, WorkdaySourceFetcher
from backend.app.scheduling.holds import PlatformHold
from backend.app.scheduling.registry import SourceRegistry
from backend.app.scheduling.runtime import SchedulerRuntime
from backend.app.scheduling.types import SourceDefinition, SourceType

NOW = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
DAY = 24 * 60 * 60


class Clock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def workday(account: str, interval: int = 900) -> SourceDefinition:
    return SourceDefinition(
        source_type=SourceType.WORKDAY,
        source_account=f"{account}/External",
        source_host=f"{account}.wd5.myworkdayjobs.example",
        company_name=account.title(),
        enabled=True,
        poll_interval_seconds=interval,
    )


def answer():
    return SimpleNamespace(
        fetched_count=3,
        checked_count=3,
        evaluated_count=0,
        alert_candidate_count=0,
        stale_suppressed_count=0,
        queued_notification_count=0,
    )


def runtime(sources, poller, clock, hold, *, read_days_ago=None, logger=None) -> SchedulerRuntime:
    last_good = {
        ("workday", f"{account}/External"): NOW - timedelta(days=days)
        for account, days in (read_days_ago or {}).items()
    }
    return SchedulerRuntime(
        registry=SourceRegistry(tuple(sources)),
        poller=poller,
        clock=clock,
        sleeper=lambda _seconds: None,
        concurrency=1,
        platform_limits={"workday": 1},
        holds={"workday": hold},
        last_polled=lambda: last_good,
        wall_clock=lambda: NOW,
        **({"logger": logger} if logger is not None else {}),
    )


def checked(hold: PlatformHold):
    def poller(_source):
        hold.check("workday")
        return answer()

    return poller


def order(pace: SchedulerRuntime, now: float) -> list[str]:
    return [source.source_account.split("/")[0] for source in pace._due_sources(now)]


def test_a_hold_says_how_long_is_left_and_how_long_it_has_been_free() -> None:
    clock = Clock(0.0)
    hold = PlatformHold(clock=clock)
    assert hold.remaining() == 0.0 and hold.free_for() == math.inf
    hold.hold(DAY)
    clock.now = 600.0
    assert hold.remaining() == DAY - 600.0 and hold.free_for() == 0.0
    clock.now = DAY + 900.0
    assert hold.remaining() == 0.0 and hold.free_for() == 900.0


def test_a_held_turn_waits_for_the_stops_end_and_logs_one_line(caplog) -> None:
    clock = Clock()
    hold = PlatformHold(clock=clock)
    hold.hold(DAY + 0.5)
    sources = [workday("alder"), workday("birch", interval=3600)]
    pace = runtime(sources, checked(hold), clock, hold, logger=logging.getLogger("ace.test.stop"))

    with caplog.at_level(logging.INFO, logger="ace.test.stop"):
        pace.run_due_sources()

    end = math.ceil(100.0 + DAY + 0.5)
    # Both wait for the stop's end, the same moment, not their own 15 minutes or hour.
    assert {pace._next_due_at[source.identity] for source in sources} == {end}
    held = [record for record in caplog.records if record.getMessage().startswith("source_poll_held")]
    assert len(held) == 2 and all(record.exc_info is None for record in held)
    assert not any(record.getMessage().startswith("source_poll_failed") for record in caplog.records)
    # Held boards ask nothing and are counted apart, as before.
    assert pace.pace_summary()["held_by_type"] == {"workday": 2}
    assert pace.activity_since(NOW - timedelta(minutes=1)).poll_attempts == 0

    # No more turns until the stop ends: a day, not 96 or 24 turns a board.
    clock.now = end - 1
    assert order(pace, clock.now) == []


def test_when_the_stop_ends_boards_with_matching_roles_go_first_longest_unread_first() -> None:
    clock = Clock()
    hold = PlatformHold(clock=clock)
    hold.hold(DAY)
    # In name order on purpose: the name no longer decides.
    sources = [workday("alder"), workday("aspen"), workday("birch"), workday("cedar", interval=3600)]
    pace = runtime(
        sources, checked(hold), clock, hold,
        read_days_ago={"alder": 2, "aspen": 1, "birch": 6, "cedar": 9},
    )
    pace.run_due_sources()

    clock.now = math.ceil(100.0 + DAY)
    # Matching boards (read every 15 minutes) first, longest unread first; the hourly board after them.
    assert order(pace, clock.now) == ["birch", "alder", "aspen", "cedar"]


def test_the_next_days_few_answers_go_to_the_boards_still_waiting() -> None:
    clock = Clock()
    hold = PlatformHold(clock=clock)
    hold.hold(DAY)
    sources = [workday("alder"), workday("aspen"), workday("birch")]
    read: list[str] = []

    def poller(source):
        hold.check("workday")
        read.append(source.source_account.split("/")[0])
        # Workday answers one request, then its bot check stops it for a day again.
        hold.hold(DAY)
        return answer()

    pace = runtime(sources, poller, clock, hold, read_days_ago={"alder": 2, "aspen": 1, "birch": 6})
    pace.run_due_sources()
    clock.now = math.ceil(100.0 + DAY)
    pace.run_due_sources()
    assert read == ["birch"]

    clock.now = max(pace._next_due_at.values())
    pace.run_due_sources()
    assert read == ["birch", "alder"]


def test_boards_without_a_stop_keep_their_order() -> None:
    clock = Clock()
    hold = PlatformHold(clock=clock)
    sources = [workday("alder"), workday("birch", interval=3600)]
    pace = runtime(sources, checked(hold), clock, hold)
    pace._next_due_at[sources[1].identity] = clock.now - 600
    pace._next_due_at[sources[0].identity] = clock.now - 60
    assert order(pace, clock.now) == ["alder", "birch"]
    pace._next_due_at[sources[1].identity] = clock.now - 7 * 3600
    assert order(pace, clock.now) == ["birch", "alder"]


def test_for_an_hour_after_a_stop_each_board_is_read_by_its_sitemap() -> None:
    moments = [NOW]
    hold_clock = Clock(0.0)
    hold = PlatformHold(clock=hold_clock)
    quick: list[bool] = []

    def fetcher(**kwargs):
        quick.append(kwargs["quick"])
        return []

    fetch = WorkdaySourceFetcher(
        fetcher=fetcher,
        clock=lambda: moments[0],
        posted_lookup=lambda source: {},
        detail_lookup=lambda source: {},
        hold=hold,
    )
    board = workday("alder")
    fetch(board)  # A board first seen here starts on quick reads.

    hold.hold(DAY)
    moments[0] = NOW + WORKDAY_FULL_READ_EVERY + timedelta(hours=1)
    hold_clock.now = DAY + 600.0  # Ten minutes after the stop ended: the full read waits.
    fetch(board)
    hold_clock.now = DAY + WORKDAY_FULL_AFTER_STOP.total_seconds()  # An hour of answers: the full read goes.
    fetch(board)
    hold_clock.now += 900.0
    fetch(board)
    assert quick == [True, True, False, True]


def test_a_platform_never_stopped_reads_in_full_once_a_day() -> None:
    moments = [NOW]
    quick: list[bool] = []
    fetch = WorkdaySourceFetcher(
        fetcher=lambda **kwargs: quick.append(kwargs["quick"]) or [],
        clock=lambda: moments[0],
        posted_lookup=lambda source: {},
        detail_lookup=lambda source: {},
        hold=PlatformHold(clock=Clock(0.0)),
    )
    board = workday("alder")
    fetch(board)
    moments[0] = NOW + WORKDAY_FULL_READ_EVERY
    fetch(board)
    assert quick == [True, False]
