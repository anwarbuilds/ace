"""The pace ACE really asks of its boards, kept where the capacity box reads it (owner, 2026-12-04).

The box ("Can ace keep up?") compared the reads done with one read per board
per planned interval, so boards the scheduler slows on purpose (a gone board
every six hours or once a day, a refused board under backoff) and a stopped
platform's boards counted as reads owed. Each maintenance run writes the
scheduler's own figure (``SchedulerRuntime.pace_summary``) into the newest
daily record, beside the platform holds; the box uses it while it is fresh.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from backend.app.db.models import RecallRunRecord

KEY = "pace"

# Maintenance writes every half hour; older than this, the box counts boards
# at their plan again.
FRESH_FOR = timedelta(minutes=90)

LOOK_BACK = timedelta(days=2)


def remember_pace(session: Session, pace: dict, *, now: datetime) -> bool:
    """Write the scheduler's pace into the newest daily record."""

    run = session.scalars(sa.select(RecallRunRecord).order_by(RecallRunRecord.day.desc()).limit(1)).first()
    if run is None:
        return False
    summary = dict(run.summary or {})
    summary[KEY] = {**pace, "set_at": now.isoformat()}
    run.summary = summary
    return True


def fresh_pace(session: Session, *, now: datetime) -> dict | None:
    """The newest pace written within ``FRESH_FOR``, or None."""

    since = (now - LOOK_BACK).date()
    best: dict | None = None
    best_at: datetime | None = None
    for summary in session.scalars(sa.select(RecallRunRecord.summary).where(RecallRunRecord.day >= since)):
        pace = (summary or {}).get(KEY)
        if not isinstance(pace, dict):
            continue
        try:
            set_at = datetime.fromisoformat(str(pace.get("set_at")))
        except ValueError:
            continue
        if best_at is None or set_at > best_at:
            best, best_at = pace, set_at
    if best is None or best_at is None or now - best_at > FRESH_FOR:
        return None
    return best


__all__ = ["FRESH_FOR", "KEY", "fresh_pace", "remember_pace"]
