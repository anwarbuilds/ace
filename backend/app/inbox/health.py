"""Gmail connection health (INB-02): one answer for the sidebar, Inbox and Coverage.

Read only, from what the connection already records: its state, the last
successful check and the last error. The background monitor checks Gmail every
few minutes and a successful check always moves ``last_synced_at``, so no
successful check for ``STALE_AFTER`` means Gmail has stopped being read,
whatever the reason, even when no error was recorded.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.app.db.models import GmailConnectionRecord

STALE_AFTER = timedelta(minutes=15)


def _utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def stop_reason(error: str | None) -> str:
    """Why a saved connection stopped, in one plain sentence (never the raw provider text)."""

    text = (error or "").casefold()
    if "authorization" in text:
        return "Google ended ACE's permission to read your email."
    if "denied" in text:
        return "Google denied ACE access to your Gmail."
    return "Google refused ACE's saved Gmail connection."


def gmail_health(
    conn: GmailConnectionRecord | None,
    *,
    now: datetime,
    configured: bool,
    background: bool,
) -> dict:
    """The connection's health: a status, whether it needs the owner, and the last good check.

    ``attention`` is true whenever ACE is not reading new email by itself: the
    connection failed, the owner paused it, or checks stopped for 15 minutes.
    """

    last = _utc(conn.last_synced_at) if conn else None
    answer = {
        "status": "ok",
        "attention": False,
        "tone": "ok",
        "last_good_check_at": last.isoformat() if last else None,
        "reason": None,
    }
    if not configured:
        return {**answer, "status": "not_set_up", "tone": "off"}
    if conn is None or not conn.encrypted_refresh_token:
        return {**answer, "status": "not_connected", "tone": "off"}
    if conn.state == "error":
        return {**answer, "status": "stopped", "attention": True, "tone": "stop", "reason": stop_reason(conn.last_error)}
    if conn.state == "paused":
        return {**answer, "status": "paused", "attention": True, "tone": "warn",
                "reason": "Gmail reading is paused, so ACE is not reading new email."}
    if conn.state != "ready":
        return {**answer, "status": "stopped", "attention": True, "tone": "stop", "reason": stop_reason(conn.last_error)}
    if not background:
        # Background checks are switched off on this server: email is read only on Sync now.
        return {**answer, "status": "manual", "tone": "off"}
    if last is None or now - last > STALE_AFTER:
        if conn.last_error:
            return {**answer, "status": "failing", "attention": True, "tone": "warn",
                    "reason": "Google keeps answering with a temporary error."}
        return {**answer, "status": "checks_stopped", "attention": True, "tone": "stop",
                "reason": "ACE has stopped checking your email and Google reported no problem."}
    return answer
