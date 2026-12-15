"""INB-02: Gmail connection health, from fictional connections and provider errors only."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from backend.app.api.routers import inbox
from backend.app.config import get_settings
from backend.app.db.models import GmailConnectionRecord
from backend.app.inbox import gmail
from backend.app.inbox.health import STALE_AFTER, gmail_health, stop_reason
from backend.app.inbox.monitor import check_connections
from backend.tests.test_gmail_reads import owner_request
from backend.tests.test_inbox_persistence import database  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 15, 22, 0, tzinfo=timezone.utc)


def connection(state="ready", last=NOW - timedelta(minutes=2), error=None, token=b"fixture"):
    return GmailConnectionRecord(owner_id=1, email="fictional@example.test", encrypted_refresh_token=token,
                                 scope="gmail.readonly", state=state, last_synced_at=last, last_error=error)


def health(conn, *, configured=True, background=True, now=NOW):
    return gmail_health(conn, now=now, configured=configured, background=background)


def test_a_recent_check_is_healthy_and_needs_nothing():
    answer = health(connection())
    assert answer == {"status": "ok", "attention": False, "tone": "ok",
                      "last_good_check_at": (NOW - timedelta(minutes=2)).isoformat(), "reason": None}


def test_a_failed_grant_stops_with_a_plain_reason_and_the_last_good_check():
    answer = health(connection(state="error", last=NOW - timedelta(minutes=5),
                               error="Gmail authorization is no longer valid. Reconnect Gmail."))
    assert answer["status"] == "stopped" and answer["attention"] and answer["tone"] == "stop"
    assert answer["reason"] == "Google ended ACE's permission to read your email."
    assert answer["last_good_check_at"] == (NOW - timedelta(minutes=5)).isoformat()


@pytest.mark.parametrize("error,reason", [
    ("Gmail authorization expired or could not be refreshed.", "Google ended ACE's permission to read your email."),
    ("Google denied Gmail access. Check Gmail API and read-only permission in the Google project.",
     "Google denied ACE access to your Gmail."),
    ("Gmail read could not be completed.", "Google refused ACE's saved Gmail connection."),
    (None, "Google refused ACE's saved Gmail connection."),
])
def test_stop_reasons_are_plain_and_never_the_raw_provider_text(error, reason):
    assert stop_reason(error) == reason


def test_checks_that_quietly_stop_for_fifteen_minutes_need_attention_even_with_no_error():
    assert health(connection(last=NOW - STALE_AFTER))["status"] == "ok"
    answer = health(connection(last=NOW - STALE_AFTER - timedelta(seconds=1)))
    assert answer["status"] == "checks_stopped" and answer["attention"] and answer["tone"] == "stop"


def test_temporary_errors_that_last_fifteen_minutes_are_a_softer_warning():
    answer = health(connection(last=NOW - timedelta(minutes=40), error="fictional outage"))
    assert answer["status"] == "failing" and answer["attention"] and answer["tone"] == "warn"
    # A temporary error that a later check has not yet replaced is not a warning by itself.
    assert health(connection(last=NOW - timedelta(minutes=3), error="fictional outage"))["status"] == "ok"


def test_a_connection_never_checked_since_it_started_reading_is_stopped():
    assert health(connection(last=None))["status"] == "checks_stopped"


def test_paused_reading_is_shown_because_ace_reads_no_new_email():
    answer = health(connection(state="paused"))
    assert answer["status"] == "paused" and answer["attention"] and answer["tone"] == "warn"


@pytest.mark.parametrize("conn,configured,status", [
    (None, True, "not_connected"),
    (connection(token=b""), True, "not_connected"),
    (connection(), False, "not_set_up"),
])
def test_nothing_to_watch_is_never_an_alarm(conn, configured, status):
    answer = health(conn, configured=configured)
    assert answer["status"] == status and not answer["attention"] and answer["tone"] == "off"


def test_switched_off_background_checks_are_not_an_alarm():
    answer = health(connection(last=NOW - timedelta(days=2)), background=False)
    assert answer["status"] == "manual" and not answer["attention"]


def test_an_unknown_state_is_treated_as_stopped():
    assert health(connection(state="disconnected"))["status"] == "stopped"


def test_a_naive_last_check_time_is_read_as_utc():
    answer = health(connection(last=(NOW - timedelta(minutes=20)).replace(tzinfo=None)))
    assert answer["status"] == "checks_stopped"
    assert answer["last_good_check_at"] == (NOW - timedelta(minutes=20)).isoformat()


@pytest.fixture
def monitored(database, monkeypatch):  # noqa: F811
    db, conn = database
    monkeypatch.setenv("GMAIL_BACKGROUND_SYNC_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(inbox, "_settings_ready", lambda: True)
    conn.last_synced_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    return db, conn, sessionmaker(bind=db.get_bind(), expire_on_commit=False)


def test_a_revoked_grant_seen_by_the_monitor_reaches_the_inbox_and_the_health_route(monitored, monkeypatch):
    db, conn, sessions = monitored
    assert inbox.health(owner_request(), db)["status"] == "ok"

    def revoked(*args, **kwargs):
        raise gmail.GmailError("Gmail authorization is no longer valid. Reconnect Gmail.")

    monkeypatch.setattr(inbox, "sync_once", revoked)
    check_connections(sessions)
    db.expire_all()
    answer = inbox.health(owner_request(), db)
    assert answer["status"] == "stopped" and answer["attention"]
    assert answer["reason"] == "Google ended ACE's permission to read your email."
    assert inbox.connection(owner_request(), db)["health"] == answer


def test_a_temporary_outage_seen_by_the_monitor_warns_only_once_checks_are_old(monitored, monkeypatch):
    db, conn, sessions = monitored

    def outage(*args, **kwargs):
        raise gmail.GmailTemporaryError("fictional outage")

    monkeypatch.setattr(inbox, "sync_once", outage)
    check_connections(sessions)
    db.expire_all()
    assert conn.state == "ready" and inbox.health(owner_request(), db)["status"] == "ok"
    conn.last_synced_at = datetime.now(timezone.utc) - timedelta(minutes=30)
    db.commit()
    assert inbox.health(owner_request(), db)["status"] == "failing"


def test_the_health_route_requires_the_signed_in_owner(monitored):
    db, _conn, _sessions = monitored
    from types import SimpleNamespace
    with pytest.raises(Exception):
        inbox.health(SimpleNamespace(state=SimpleNamespace(principal=None)), db)
