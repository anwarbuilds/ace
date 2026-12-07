"""Gone boards are asked less often, and only new failures make a pull "Partial" (owner, 2026-12-02).

A board that answered "not found" or an empty list on every read for a day is asked every six hours, after a week
once a day, and goes straight back to its plan on a good read. Nothing is closed on such an answer. A failure marks a
pull only when its board had been reading fine. Fictional boards only.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx

from backend.app.persistence.service import process_snapshot
from backend.app.scheduling import runtime as runtime_module
from backend.app.scheduling.holds import PlatformHeld
from backend.app.scheduling.registry import SourceRegistry
from backend.app.scheduling.runtime import SchedulerRuntime
from backend.app.scheduling.types import SourceDefinition, SourceType

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
SIX_HOURS = runtime_module.GONE_SLOW_SECONDS
ONE_DAY = runtime_module.GONE_DAILY_SECONDS


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Wall:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def board(account: str = "example-co", interval: int = 900) -> SourceDefinition:
    return SourceDefinition(
        source_type=SourceType.GREENHOUSE,
        source_account=account,
        company_name="Example Co",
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


def status(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://boards.example.test/v1/boards/example-co/jobs")
    return httpx.HTTPStatusError(str(code), request=request, response=httpx.Response(code, request=request))


def empty() -> ValueError:
    return ValueError("Refusing to process an empty source snapshot as authoritative.")


def runtime(sources, poller, *, last_good=None, clock=None, wall=None):
    return SchedulerRuntime(
        registry=SourceRegistry(tuple(sources)),
        poller=poller,
        clock=clock or Clock(),
        sleeper=lambda _seconds: None,
        last_polled=lambda: dict(last_good or {}),
        wall_clock=wall or Wall(),
    )


def raises(error):
    def poller(_source):
        raise error

    return poller


def test_a_board_not_found_for_a_day_is_asked_every_six_hours() -> None:
    gone = runtime([board()], raises(status(404)), last_good={("greenhouse", "example-co"): NOW - timedelta(days=2)})

    assert gone.run_due_sources().failed_count == 1
    assert gone.seconds_until_next_poll() == SIX_HOURS


def test_after_a_week_it_is_asked_once_a_day() -> None:
    gone = runtime([board()], raises(status(410)), last_good={("greenhouse", "example-co"): NOW - timedelta(days=8)})

    gone.run_due_sources()

    assert gone.seconds_until_next_poll() == ONE_DAY


def test_an_empty_answer_counts_like_not_found() -> None:
    gone = runtime([board()], raises(empty()), last_good={("greenhouse", "example-co"): NOW - timedelta(days=3)})

    gone.run_due_sources()

    assert gone.seconds_until_next_poll() == SIX_HOURS


def test_persistence_still_refuses_an_empty_answer_in_the_words_the_scheduler_reads() -> None:
    try:
        process_snapshot(SimpleNamespace(), source="greenhouse", source_account="example-co", jobs=[],
                         observed_at=NOW)
    except ValueError as error:
        assert runtime_module._gone_answer(error) == "empty"
    else:  # pragma: no cover - the refusal is the point
        raise AssertionError("an empty snapshot was accepted")


def test_a_wrapped_not_found_is_still_not_found() -> None:
    class AdapterError(Exception):
        pass

    def poller(_source):
        try:
            raise status(404)
        except httpx.HTTPStatusError as exc:
            raise AdapterError("board unavailable") from exc

    gone = runtime([board()], poller, last_good={("greenhouse", "example-co"): NOW - timedelta(days=2)})
    gone.run_due_sources()

    assert gone.seconds_until_next_poll() == SIX_HOURS


def test_a_board_that_read_fine_today_keeps_its_plan() -> None:
    fresh = runtime([board()], raises(status(404)), last_good={("greenhouse", "example-co"): NOW - timedelta(hours=1)})

    fresh.run_due_sources()

    assert fresh.seconds_until_next_poll() == 900


def test_other_errors_keep_the_plan_however_long_a_board_has_failed() -> None:
    for error in (status(503), status(500), RuntimeError("timed out")):
        broken = runtime([board()], raises(error), last_good={("greenhouse", "example-co"): NOW - timedelta(days=3)})
        broken.run_due_sources()
        assert broken.seconds_until_next_poll() == 900, error


def test_a_refusal_keeps_its_own_backoff() -> None:
    refused = runtime([board()], raises(status(429)), last_good={("greenhouse", "example-co"): NOW - timedelta(days=9)})

    refused.run_due_sources()

    assert refused.seconds_until_next_poll() == 1800


def test_a_board_never_read_slows_after_a_day_of_failing_here() -> None:
    clock, wall = Clock(), Wall()
    never = runtime([board(interval=300)], raises(status(404)), clock=clock, wall=wall)

    never.run_due_sources()
    assert never.seconds_until_next_poll() == 300

    clock.advance(25 * 3600)
    wall.advance(25 * 3600)
    never.run_due_sources()

    assert never.seconds_until_next_poll() == SIX_HOURS


def test_the_first_good_read_puts_it_back_on_its_plan() -> None:
    clock, wall = Clock(), Wall()
    answers = [status(404), None, status(404)]

    def poller(_source):
        nxt = answers.pop(0)
        if nxt is not None:
            raise nxt
        return answer()

    back = runtime([board()], poller, clock=clock, wall=wall,
                   last_good={("greenhouse", "example-co"): NOW - timedelta(days=2)})

    back.run_due_sources()
    assert back.seconds_until_next_poll() == SIX_HOURS

    clock.advance(SIX_HOURS)
    wall.advance(SIX_HOURS)
    assert back.run_due_sources().succeeded_count == 1
    assert back.seconds_until_next_poll() == 900

    # Gone again just after a good read: it was reading fine, so it keeps its plan.
    clock.advance(900)
    wall.advance(900)
    back.run_due_sources()
    assert back.seconds_until_next_poll() == 900


def test_only_a_board_that_was_reading_fine_makes_a_pull_partial() -> None:
    sources = [board("long-gone"), board("fine-until-now"), board("held-by-its-platform")]

    def poller(source):
        if source.source_account == "held-by-its-platform":
            raise PlatformHeld("example is paused after refusals; this read waits for the pause to end")
        raise status(404)

    wall = Wall()
    mixed = runtime(sources, poller, wall=wall, last_good={
        ("greenhouse", "long-gone"): NOW - timedelta(days=3),
        ("greenhouse", "fine-until-now"): NOW - timedelta(minutes=20),
        ("greenhouse", "held-by-its-platform"): NOW - timedelta(minutes=30),
    })

    mixed.run_due_sources()
    activity = mixed.activity_since(NOW - timedelta(minutes=1))

    # A turn its platform's stop held back made no request: no read, no failure (2026-12-04).
    assert activity.failed == 2
    assert activity.sources_attempted == 2
    assert activity.failed_new == 1


def test_too_many_requests_is_a_pace_answer_not_a_breakage():
    """Workable answers 429 to most reads and lets a board through now and then."""

    sources = [board("paced"), board("forbidden")]

    def poller(source):
        raise status(429 if source.source_account == "paced" else 403)

    paced = runtime(sources, poller, last_good={
        ("greenhouse", "paced"): NOW - timedelta(hours=2),
        ("greenhouse", "forbidden"): NOW - timedelta(hours=2),
    })
    paced.run_due_sources()
    activity = paced.activity_since(NOW - timedelta(minutes=1))

    assert activity.failed == 2 and activity.failed_new == 1
