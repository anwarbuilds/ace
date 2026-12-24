"""A platform's lasting hold, kept where a scheduler restart finds it (owner, 2026-12-02).

A Workday bot check stops every Workday read for a day. The stop lived only in
the scheduler's memory, so a release restart lifted it within minutes of a
challenge: on 2026-12-02 Workday challenged ACE at its first request after the
day ended, and any release would have asked again at once. The end of the
stop is written into the newest daily record (``recall_runs.summary``, where
FreeHire, YC and Hacker News keep their marks) and read back at start.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging

import sqlalchemy as sa
from sqlalchemy.orm import Session

from backend.app.db.models import RecallRunRecord

LOGGER = logging.getLogger("ace.scheduler.holds")

KEY = "platform_holds"

LOOK_BACK = timedelta(days=3)


def _until(mark: object) -> datetime | None:
    if not isinstance(mark, dict) or not mark.get("until"):
        return None
    try:
        return datetime.fromisoformat(str(mark["until"]))
    except ValueError:
        return None


def remember_hold(
    session: Session,
    platform: str,
    *,
    until: datetime,
    now: datetime,
    checks_in_row: int | None = None,
) -> bool:
    """Write a hold's end into the newest daily record, never shortening one already there.

    ``checks_in_row`` (bot checks with no plain answer between them, which
    double the next stop) is written as given; 0 records a plain answer.
    """

    # Locked while it is changed: the API and the scheduler both write here, and neither may undo the other's mark.
    run = session.scalars(
        sa.select(RecallRunRecord).order_by(RecallRunRecord.day.desc()).limit(1).with_for_update()
    ).first()
    if run is None:
        return False
    summary = dict(run.summary or {})
    holds = dict(summary.get(KEY) or {})
    mark = dict(holds.get(platform) or {})
    held = _until(mark)
    changed = False
    if held is None or held < until:
        mark["until"] = until.isoformat()
        mark["set_at"] = now.isoformat()
        changed = True
    if checks_in_row is not None and mark.get("checks_in_row") != int(checks_in_row):
        mark["checks_in_row"] = int(checks_in_row)
        changed = True
    if not changed:
        return True
    holds[platform] = mark
    summary[KEY] = holds
    run.summary = summary
    return True


def lasting_hold(session: Session, platform: str, *, now: datetime) -> datetime | None:
    """The end of the platform's hold still in force, from the last few daily records, or None."""

    since = (now - LOOK_BACK).date()
    latest = None
    for summary in session.scalars(sa.select(RecallRunRecord.summary).where(RecallRunRecord.day >= since)):
        held = _until(((summary or {}).get(KEY) or {}).get(platform))
        if held is not None and (latest is None or held > latest):
            latest = held
    return latest if latest is not None and latest > now else None


def checks_in_row(session: Session, platform: str, *, now: datetime) -> int:
    """Bot checks in a row from the newest daily record that holds the platform's mark.

    A mark written before the count was kept (2026-12-04) stands for one bot
    check; no mark in the last few records is none.
    """

    since = (now - LOOK_BACK).date()
    for summary in session.scalars(
        sa.select(RecallRunRecord.summary).where(RecallRunRecord.day >= since).order_by(RecallRunRecord.day.desc())
    ):
        mark = ((summary or {}).get(KEY) or {}).get(platform)
        if isinstance(mark, dict):
            try:
                return max(0, int(mark.get("checks_in_row", 1)))
            except (TypeError, ValueError):
                return 1
    return 0


# The polite gate's own stops after a bot check on a site (backend/app/polite.py), kept under "site:<site>" in the
# same marks so a restart does not ask a site that challenged ACE again within its stop (2026-12-16: apera.ai and
# atom.com challenged ACE, a release restart forgot it, and both were asked again within the hour). A stop can last up
# to 30 days, longer than the marks are looked back for platforms, so sites look back further.
SITE_PREFIX = "site:"
SITE_LOOK_BACK = timedelta(days=31)


def site_holds(session: Session, *, now: datetime) -> dict[str, tuple[datetime, int]]:
    """Each site's newest stop end and bot checks in a row from the recent daily records, ended stops included."""

    since = (now - SITE_LOOK_BACK).date()
    found: dict[str, tuple[datetime, int]] = {}
    for summary in session.scalars(sa.select(RecallRunRecord.summary).where(RecallRunRecord.day >= since)):
        for key, mark in ((summary or {}).get(KEY) or {}).items():
            if not str(key).startswith(SITE_PREFIX):
                continue
            until = _until(mark)
            if until is None:
                continue
            try:
                checks = max(0, int(mark.get("checks_in_row", 1)))
            except (TypeError, ValueError):
                checks = 1
            site = str(key)[len(SITE_PREFIX):]
            held = found.get(site)
            if held is None or until > held[0] or (until == held[0] and checks != held[1]):
                found[site] = (until, checks)
    return found


# Every Workday career site, as the polite gate counts sites (polite.site_of).
WORKDAY_SITES = ("myworkdayjobs.com", "myworkdaysite.com")


def share_stops(gate, workday, session_factory: Callable[[], Session]) -> tuple[int, int]:
    """Every program of ACE keeps the same stops: written down here, read back now and while it runs (2026-12-23).

    The scheduler wrote its stops down and read them back at start. The API,
    whose logo reader opens employers' pages, knew none of them: during
    Workday's daily stop it could still ask a Workday career site for a logo,
    and a site that had challenged the scheduler could be asked by the API.
    ``gate`` is the program's polite gate, ``workday`` its Workday stop
    (``HOLDS["workday"]``). Returns how many site stops are in force and how
    many are remembered.
    """

    gate.share_hold(WORKDAY_SITES, workday)

    def write(platform: str, until: datetime, count: int) -> None:
        with session_factory() as session:
            kept = remember_hold(session, platform, until=until, now=datetime.now(timezone.utc), checks_in_row=count)
            session.commit()
        if not kept:
            LOGGER.warning("hold_not_recorded platform=%s reason=no_daily_record", platform)

    def look() -> tuple[int, int]:
        now = datetime.now(timezone.utc)
        with session_factory() as session:
            workday_until = lasting_hold(session, "workday", now=now)
            workday_checks = checks_in_row(session, "workday", now=now)
            sites = site_holds(session, now=now)
        mine = workday.lasting_until()
        if workday_until is not None and (mine is None or workday_until > mine):
            workday.hold_lasting((workday_until - now).total_seconds(), now=now, record=False)
            workday.resume_checks_in_row(workday_checks)
            LOGGER.info("workday_hold_resumed until=%s checks_in_row=%d", workday_until.isoformat(), workday_checks)
        in_force = sum(gate.restore_hold(site, until, count, now=now) for site, (until, count) in sites.items())
        return in_force, len(sites)

    workday.keep_lasting_with(lambda until, count: write("workday", until, count))
    gate.record_hold = lambda site, until, count: write(SITE_PREFIX + site, until, count)
    gate.read_stops = look
    try:
        with session_factory() as session:
            # An ended stop still leaves its count, which the next bot check counts on from.
            workday.resume_checks_in_row(checks_in_row(session, "workday", now=datetime.now(timezone.utc)))
        return look()
    except Exception:
        # Not knowing must not end a stop early: the log says so, and the gate looks again before it next sends.
        LOGGER.exception("holds_unreadable")
        return 0, 0


def join_gate(session_factory: Callable[[], Session]) -> None:
    """Put this program behind the polite gate with ACE's shared stops: the API, and every script that reads sites."""

    from backend.app import polite
    from backend.app.scheduling.holds import HOLDS

    share_stops(polite.install(), HOLDS["workday"], session_factory)


__all__ = [
    "KEY", "SITE_PREFIX", "WORKDAY_SITES", "checks_in_row", "join_gate", "lasting_hold", "remember_hold", "share_stops",
    "site_holds",
]
