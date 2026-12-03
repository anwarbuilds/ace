"""A platform's lasting hold, kept where a scheduler restart finds it (owner, 2026-12-02).

A Workday bot check stops every Workday read for a day. The stop lived only in
the scheduler's memory, so a release restart lifted it within minutes of a
challenge: on 2026-12-02 Workday challenged ACE at its first request after the
day ended, and any release would have asked again at once. The end of the
stop is written into the newest daily record (``recall_runs.summary``, where
FreeHire, YC and Hacker News keep their marks) and read back at start.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from backend.app.db.models import RecallRunRecord

KEY = "platform_holds"

LOOK_BACK = timedelta(days=3)


def _until(mark: object) -> datetime | None:
    if not isinstance(mark, dict) or not mark.get("until"):
        return None
    try:
        return datetime.fromisoformat(str(mark["until"]))
    except ValueError:
        return None


def remember_hold(session: Session, platform: str, *, until: datetime, now: datetime) -> bool:
    """Write a hold's end into the newest daily record, never shortening one already there."""

    run = session.scalars(sa.select(RecallRunRecord).order_by(RecallRunRecord.day.desc()).limit(1)).first()
    if run is None:
        return False
    summary = dict(run.summary or {})
    holds = dict(summary.get(KEY) or {})
    held = _until(holds.get(platform))
    if held is not None and held >= until:
        return True
    holds[platform] = {"until": until.isoformat(), "set_at": now.isoformat()}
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


__all__ = ["KEY", "lasting_hold", "remember_hold"]
