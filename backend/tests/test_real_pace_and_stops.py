"""Chat 10 (owner, 2026-12-04): Partial after a clean day, real pace in the capacity box, longer Workday stops.

- A failure marks a pull "Partial" only when its board had no failure in the day before.
- A turn held back by its platform's stop is no read: it is not counted.
- The scheduler reports the pace it really asks (gone and refused boards slowed, held boards apart), and the
  capacity box uses it, leaving a stopped platform out of both sides.
- Each Workday bot check in a row doubles the stop (1, 2, 4, then 7 days); a plain answer to a request sent outside
  a stop starts over; checks and answers to requests already sent when a stop began change nothing; no request is
  sent while a stop is in force.

Fictional boards and hosts only.
"""

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.adapters.workday import stop_at_bot_check, workday_client
from backend.app.coverage.capacity import capacity_report
from backend.app.db.base import Base
from backend.app.db.models import JobSourceRecord, PollSessionRecord, RecallRunRecord, SourceState
from backend.app.scheduling.holds import PlatformHeld, PlatformHold, bot_check_stop_seconds
from backend.app.scheduling.lasting_holds import KEY, checks_in_row, remember_hold
from backend.app.scheduling.pace_record import fresh_pace, remember_pace
from backend.tests.test_gone_boards import NOW, Wall, answer, board, empty, runtime, status

DAY = 24 * 60 * 60


# Partial after a clean day ------------------------------------------------------------------------------------


def test_a_board_that_failed_within_the_day_before_does_not_mark_the_pull_again() -> None:
    """Sig's career site (fictional here) answered empty between good reads every hour of 2026-12-04."""

    answers = iter([empty(), answer(), empty(), answer()])

    def poller(_source):
        value = next(answers)
        if isinstance(value, Exception):
            raise value
        return value

    wall = Wall()
    flapping = runtime([board("flapping")], poller, wall=wall,
                       last_good={("greenhouse", "flapping"): NOW - timedelta(minutes=20)})

    flapping.run_due_sources()
    assert flapping.activity_since(NOW - timedelta(minutes=1)).failed_new == 1

    for _ in range(3):
        wall.advance(900)
        flapping._next_due_at[board("flapping").identity] = 0.0
        flapping.run_due_sources()

    # The second failure, 30 minutes after the first, is already known.
    since = NOW + timedelta(minutes=1)
    activity = flapping.activity_since(since)
    assert activity.failed == 1 and activity.failed_new == 0


def test_a_failure_after_a_clean_day_marks_the_pull_again() -> None:
    answers = iter([empty(), answer(), empty()])

    def poller(_source):
        value = next(answers)
        if isinstance(value, Exception):
            raise value
        return value

    wall = Wall()
    later = runtime([board("later")], poller, wall=wall,
                    last_good={("greenhouse", "later"): NOW - timedelta(minutes=20)})
    later.run_due_sources()
    wall.advance(DAY / 2)
    later._next_due_at[board("later").identity] = 0.0
    later.run_due_sources()
    wall.advance(DAY / 2 + 60)
    later._next_due_at[board("later").identity] = 0.0
    later.run_due_sources()

    assert later.activity_since(wall() - timedelta(minutes=1)).failed_new == 1


# Held turns and the real pace ---------------------------------------------------------------------------------


def test_a_turn_held_by_its_platform_is_no_read_and_asks_nothing() -> None:
    sources = [board("reading"), board("held"), board("gone", interval=900)]

    def poller(source):
        if source.source_account == "held":
            raise PlatformHeld("example is paused after refusals; this read waits for the pause to end")
        if source.source_account == "gone":
            raise status(404)
        return answer()

    pace = runtime(sources, poller, last_good={
        ("greenhouse", "reading"): NOW - timedelta(minutes=20),
        ("greenhouse", "held"): NOW - timedelta(minutes=20),
        ("greenhouse", "gone"): NOW - timedelta(days=3),
    })
    pace.run_due_sources()

    activity = pace.activity_since(NOW - timedelta(minutes=1))
    assert activity.poll_attempts == 2 and activity.sources_attempted == 2

    summary = pace.pace_summary()
    # The reading board at its plan (4 an hour), the gone board every six hours, the held board apart.
    assert summary["asked_by_type"] == {"greenhouse": round(4 + 1 / 6, 1)}
    assert summary["held_by_type"] == {"greenhouse": 1}
    assert summary["slowed_by_type"] == {"greenhouse": 1}
    assert summary["boards_by_type"] == {"greenhouse": 2}


def test_a_board_not_yet_tried_counts_at_its_plan() -> None:
    fresh = runtime([board("new", interval=3600)], lambda _s: answer())
    assert fresh.pace_summary()["asked_by_type"] == {"greenhouse": 1.0}


# The capacity box ---------------------------------------------------------------------------------------------


@pytest.fixture(name="sessions")
def fixture_sessions():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


BOX_NOW = datetime(2026, 12, 4, 12, 7, tzinfo=timezone.utc)


def add_board(session, account, source_type="greenhouse", interval=900, read_ago=timedelta(minutes=5)):
    session.add(JobSourceRecord(source_type=source_type, source_account=account, company_name=f"Fictional {account}",
                                enabled=True, poll_interval_seconds=interval, discovery_source="test",
                                first_discovered_at=BOX_NOW - timedelta(days=30),
                                created_at=BOX_NOW - timedelta(days=30), updated_at=BOX_NOW))
    session.add(SourceState(source=source_type, source_account=account, initialized_at=BOX_NOW - timedelta(days=30),
                            last_success_at=BOX_NOW - read_ago, last_job_count=3))


def reads(session, per_quarter):
    start = BOX_NOW.replace(minute=0) - timedelta(hours=1)
    for quarter in range(4):
        at = start + timedelta(minutes=15 * quarter)
        session.add(PollSessionRecord(started_at=at, last_activity_at=at + timedelta(minutes=14), jobs_discovered=0,
                                      qualifying_discovered=0, boards_checked=per_quarter, postings_checked=0,
                                      sources_attempted=per_quarter, poll_attempts=per_quarter, failed_checks=0))


def daily_record(session, summary):
    session.add(RecallRunRecord(day=date(2026, 12, 4), checked_at=BOX_NOW, summary=summary, missed=[]))


def test_a_stopped_platform_is_left_out_of_both_sides(sessions) -> None:
    with sessions.begin() as session:
        for n in range(9):
            add_board(session, f"reading-{n}")
        for n in range(30):
            add_board(session, f"fabrikam-{n}/External", source_type="workday", read_ago=timedelta(days=3))
        reads(session, 9)  # 36 reads an hour, asked 36 by the reading boards
        daily_record(session, {"total": {}, KEY: {"workday": {"until": (BOX_NOW + timedelta(hours=5)).isoformat()}}})
    with sessions() as session:
        box = capacity_report(session, now=BOX_NOW)
    assert box["platforms_stopped"] == ["workday"]
    assert box["boards"] == 9 and box["reads_asked_per_hour"] == 36 and box["keeping_up"] is True
    assert box["asked_from"] == "plan"


def test_without_the_scheduler_pace_gone_boards_count_as_the_scheduler_asks_them(sessions) -> None:
    with sessions.begin() as session:
        for n in range(9):
            add_board(session, f"reading-{n}")
        add_board(session, "gone-a-while", read_ago=timedelta(days=2))  # every six hours
        add_board(session, "gone-long", read_ago=timedelta(days=9))  # once a day
        reads(session, 9)
    with sessions() as session:
        box = capacity_report(session, now=BOX_NOW)
    assert box["reads_asked_per_hour"] == round(36 + 1 / 6 + 1 / 24)
    assert box["keeping_up"] is True and box["platforms_stopped"] == []


def test_a_fresh_scheduler_pace_is_used_and_a_stale_one_is_not(sessions) -> None:
    with sessions.begin() as session:
        for n in range(9):
            add_board(session, f"reading-{n}")
        reads(session, 9)
        daily_record(session, {"total": {}})
        pace = {"asked_by_type": {"greenhouse": 30.0, "workday": 900.0, "simplify": 4.0}}
        remember_pace(session, pace, now=BOX_NOW - timedelta(minutes=20))
    with sessions() as session:
        box = capacity_report(session, now=BOX_NOW)
        # Workday counts while it is not stopped; a list (multi-employer) never does.
        assert box["asked_from"] == "scheduler" and box["reads_asked_per_hour"] == 930
        assert fresh_pace(session, now=BOX_NOW + timedelta(hours=2)) is None
        stale = capacity_report(session, now=BOX_NOW + timedelta(hours=2))
        assert stale["asked_from"] == "plan"


# Workday stops that double --------------------------------------------------------------------------------------


def challenge(url="https://fabrikam.wd5.myworkdayjobs.example/External/siteMap.xml"):
    request = httpx.Request("GET", url)
    return httpx.Response(429, headers={"cf-mitigated": "challenge"}, request=request)


def plain(url="https://contoso.wd1.myworkdayjobs.example/Careers/siteMap.xml"):
    return httpx.Response(200, text="<urlset/>", request=httpx.Request("GET", url))


def test_every_stop_lasts_a_day_however_many_checks_came_in_a_row() -> None:
    # Owner, 2026-12-07: keep asking Workday every day until it answers again.
    assert [bot_check_stop_seconds(n) // DAY for n in (1, 2, 3, 4, 5, 9)] == [1, 1, 1, 1, 1, 1]
    assert all(bot_check_stop_seconds(n) == DAY for n in (1, 2, 9))


def test_each_bot_check_in_a_row_is_counted_and_a_plain_answer_starts_over() -> None:
    clock = {"now": 100.0}
    written: list[tuple[datetime, int]] = []
    hold = PlatformHold(clock=lambda: clock["now"])
    hold.keep_lasting_with(lambda until, count: written.append((until, count)))
    check = stop_at_bot_check(hold)

    with pytest.raises(PlatformHeld):
        check(challenge())
    assert hold.checks_in_row() == 1 and written[-1][1] == 1

    # A request sent before the stop began answers after it: plain or another bot check, nothing changes.
    check(plain())
    with pytest.raises(PlatformHeld):
        check(challenge("https://northwind.wd3.myworkdayjobs.example/Jobs/siteMap.xml"))
    assert hold.checks_in_row() == 1

    clock["now"] += DAY + 1
    with pytest.raises(PlatformHeld):
        check(challenge())
    assert hold.checks_in_row() == 2 and hold.held()
    clock["now"] += DAY - 60
    assert hold.held()
    clock["now"] += 61
    assert not hold.held()

    # Workday answers a request sent outside a stop: the count starts over, and is written down.
    check(plain())
    assert hold.checks_in_row() == 0 and written[-1][1] == 0
    with pytest.raises(PlatformHeld):
        check(challenge())
    assert hold.checks_in_row() == 1
    clock["now"] += DAY - 60
    assert hold.held()
    clock["now"] += 61
    assert not hold.held()


def test_no_request_is_sent_while_a_stop_is_in_force() -> None:
    sent: list[str] = []
    hold = PlatformHold(clock=lambda: 100.0)

    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(200, text="<urlset/>")

    with workday_client(hold=hold, transport=httpx.MockTransport(handler)) as client:
        client.get("https://contoso.wd1.myworkdayjobs.example/Careers/siteMap.xml")
        hold.hold(DAY)
        with pytest.raises(PlatformHeld):
            client.get("https://contoso.wd1.myworkdayjobs.example/Careers/siteMap.xml")
    assert len(sent) == 1


def test_the_count_is_kept_in_the_daily_record_and_read_back(sessions) -> None:
    now = datetime(2026, 12, 5, 23, 10, tzinfo=timezone.utc)
    with sessions.begin() as session:
        session.add(RecallRunRecord(day=date(2026, 12, 5), checked_at=now, summary={"total": {}}, missed=[]))
        # A mark written before the count was kept stands for one bot check.
        session.flush()
        record = session.get(RecallRunRecord, 1)
        record.summary = {"total": {}, KEY: {"workday": {"until": (now + timedelta(hours=1)).isoformat()}}}
    with sessions() as session:
        assert checks_in_row(session, "workday", now=now) == 1
    with sessions.begin() as session:
        remember_hold(session, "workday", until=now + timedelta(days=2), now=now, checks_in_row=2)
    with sessions() as session:
        assert checks_in_row(session, "workday", now=now) == 2
    with sessions.begin() as session:
        # A plain answer keeps the end (never shortened) and records the count as 0.
        remember_hold(session, "workday", until=now, now=now, checks_in_row=0)
    with sessions() as session:
        mark = session.get(RecallRunRecord, 1).summary[KEY]["workday"]
        assert mark["checks_in_row"] == 0 and mark["until"] == (now + timedelta(days=2)).isoformat()
        assert checks_in_row(session, "oracle_recruiting", now=now) == 0
