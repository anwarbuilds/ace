"""Workday's day stop after a bot check survives a scheduler restart (owner, 2026-12-02). Fictional data only."""

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.adapters.workday import BOT_CHECK_HOLD_SECONDS, stop_at_bot_check
from backend.app.db.base import Base
from backend.app.db.models import RecallRunRecord
from backend.app.scheduling.holds import PlatformHeld, PlatformHold
from backend.app.scheduling.lasting_holds import KEY, lasting_hold, remember_hold

NOW = datetime(2026, 12, 2, 23, 2, 10, tzinfo=timezone.utc)


@pytest.fixture(name="sessions")
def fixture_sessions():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


def daily(sessions, day, summary=None):
    with sessions.begin() as session:
        session.add(RecallRunRecord(day=day, checked_at=NOW, summary=dict(summary or {"total": {"listed": 3}}),
                                    missed=[]))


def test_a_hold_is_written_into_the_newest_daily_record_and_read_back(sessions):
    daily(sessions, date(2026, 12, 1))
    daily(sessions, date(2026, 12, 2), {"total": {"listed": 3}, "hn": {"finished": True}})
    until = NOW + timedelta(days=1)
    with sessions.begin() as session:
        assert remember_hold(session, "workday", until=until, now=NOW)
    with sessions() as session:
        newest = session.get(RecallRunRecord, 2)
        # Other marks in the record are kept.
        assert newest.summary["hn"] == {"finished": True}
        assert newest.summary[KEY]["workday"]["until"] == until.isoformat()
        assert lasting_hold(session, "workday", now=NOW + timedelta(hours=10)) == until
        # A hold that has ended is not in force.
        assert lasting_hold(session, "workday", now=until + timedelta(seconds=1)) is None
        assert lasting_hold(session, "oracle_recruiting", now=NOW) is None


def test_a_hold_is_never_shortened(sessions):
    daily(sessions, date(2026, 12, 2))
    longer, shorter = NOW + timedelta(days=1), NOW + timedelta(hours=2)
    with sessions.begin() as session:
        remember_hold(session, "workday", until=longer, now=NOW)
        remember_hold(session, "workday", until=shorter, now=NOW)
    with sessions() as session:
        assert lasting_hold(session, "workday", now=NOW) == longer


def test_a_hold_in_an_earlier_record_still_counts(sessions):
    daily(sessions, date(2026, 12, 2))
    until = NOW + timedelta(days=1)
    with sessions.begin() as session:
        remember_hold(session, "workday", until=until, now=NOW)
    daily(sessions, date(2026, 12, 3))
    with sessions() as session:
        assert lasting_hold(session, "workday", now=NOW + timedelta(hours=20)) == until


def test_with_no_daily_record_nothing_is_written(sessions):
    with sessions.begin() as session:
        assert remember_hold(session, "workday", until=NOW + timedelta(days=1), now=NOW) is False


def test_a_restart_resumes_the_hold_and_a_lasting_hold_is_written_down():
    clock = {"now": 100.0}
    written: list[datetime] = []
    hold = PlatformHold(clock=lambda: clock["now"])
    hold.keep_lasting_with(lambda until, count: written.append(until))

    until = hold.hold_lasting(BOT_CHECK_HOLD_SECONDS, now=NOW)
    assert until == NOW + timedelta(days=1) and written == [until]
    assert hold.held() and hold.lasting_until() == until

    # A fresh process reads the end back and holds until then, without writing it again.
    restarted = PlatformHold(clock=lambda: 5.0)
    resumed = restarted.hold_lasting((until - (NOW + timedelta(hours=10))).total_seconds(),
                                     now=NOW + timedelta(hours=10), record=False)
    assert restarted.held() and resumed == until

    clock["now"] += BOT_CHECK_HOLD_SECONDS + 1
    assert not hold.held() and hold.lasting_until() is None and hold.record_lasting() is False


def test_a_hold_that_cannot_be_written_down_still_stands():
    hold = PlatformHold(clock=lambda: 100.0)

    def broken(_until, _count):
        raise RuntimeError("database unavailable")

    hold.keep_lasting_with(broken)
    hold.hold_lasting(BOT_CHECK_HOLD_SECONDS, now=NOW)
    assert hold.held()
    assert hold.record_lasting() is False


def test_a_bot_check_starts_a_lasting_hold():
    written: list[datetime] = []
    hold = PlatformHold(clock=lambda: 100.0)
    hold.keep_lasting_with(lambda until, count: written.append(until))
    request = httpx.Request("GET", "https://fabrikam.wd5.myworkdayjobs.example/External/siteMap.xml")
    response = httpx.Response(429, headers={"cf-mitigated": "challenge"}, request=request)

    with pytest.raises(PlatformHeld):
        stop_at_bot_check(hold)(response)

    assert hold.held() and len(written) == 1


def test_site_stops_are_read_back_newest_first_with_their_counts(sessions):
    from backend.app.scheduling.lasting_holds import SITE_PREFIX, site_holds

    daily(sessions, date(2026, 11, 20))
    daily(sessions, date(2026, 12, 1))
    daily(sessions, date(2026, 12, 2))
    with sessions.begin() as session:
        remember_hold(session, SITE_PREFIX + "example-cf.test", until=NOW + timedelta(days=8), now=NOW, checks_in_row=4)
        remember_hold(session, SITE_PREFIX + "ended.test", until=NOW - timedelta(hours=1), now=NOW, checks_in_row=2)
        remember_hold(session, "workday", until=NOW + timedelta(days=1), now=NOW, checks_in_row=1)
    with sessions() as session:
        kept = site_holds(session, now=NOW)
    assert kept == {"example-cf.test": (NOW + timedelta(days=8), 4), "ended.test": (NOW - timedelta(hours=1), 2)}
    # Workday's own mark is not a site stop
    assert "workday" not in kept
