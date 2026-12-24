"""The Coverage page reads the ledger and the host verdicts through these routes."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_session
from backend.app.api.main import create_app
from backend.app.auth.guard import EXTENSION_PATHS, require_auth
from backend.app.config import get_settings
from backend.app.db.base import Base
from backend.app.db.models import EmployerLead, HostPolicyRecord


NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)


@pytest.fixture(name="client")
def fixture_client():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)

    with factory.begin() as session:
        session.add(
            EmployerLead(
                company_key="fictional works",
                company_name="Fictional Works",
                origin="network",
                origin_details=["network"],
                state="waiting",
                reason="Ashby board reads. Waiting for your approval.",
                boards=[],
                first_seen_at=NOW,
                next_check_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            HostPolicyRecord(
                host="closed.wd5.myworkdayjobs.example",
                platform="workday",
                paths=["/wday/cxs/closed/External/jobs"],
                robots_verdict="refused",
                robots_detail="Robots file disallows /wday/.",
                next_check_at=NOW,
                first_seen_at=NOW,
                updated_at=NOW,
            )
        )

    get_settings.cache_clear()

    def override():
        with factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override
    app.dependency_overrides[require_auth] = lambda: None
    yield TestClient(app)
    get_settings.cache_clear()


def test_the_ledger_route_lists_filters_and_limits(client) -> None:
    body = client.get("/api/coverage/leads").json()
    assert body["total"] == 1
    assert body["rows"][0]["company"] == "Fictional Works"
    assert body["rows"][0]["state_label"] == "Good board, left out"

    assert client.get("/api/coverage/leads", params={"state": "polling"}).json()["rows"] == []
    assert client.get("/api/coverage/leads", params={"q": "works"}).json()["matched"] == 1
    assert client.get("/api/coverage/leads", params={"limit": 0}).status_code == 422
    assert client.get("/api/coverage/leads", params={"limit": 500}).status_code == 422


def test_an_unknown_state_filter_is_ignored_not_an_error(client) -> None:
    assert client.get("/api/coverage/leads", params={"state": "nonsense"}).json()["matched"] == 1


def test_the_hosts_route_reports_verdicts_and_says_refusals_are_followed(client) -> None:
    # The polite gate sends nothing robots.txt refuses (2026-12-15).
    body = client.get("/api/coverage/hosts").json()
    assert body["enforcing"] is True
    assert body["refused"] == 1
    assert body["refused_hosts"][0]["host"] == "closed.wd5.myworkdayjobs.example"
    assert body["groups"][0]["label"] == "Workday"
    assert body["groups"][0]["terms"]["verdict"] == "restricted"


def test_a_stolen_extension_token_cannot_read_either_route() -> None:
    assert "/api/coverage/leads" not in EXTENSION_PATHS
    assert "/api/coverage/hosts" not in EXTENSION_PATHS


def test_the_capacity_route_answers_with_the_three_numbers(client) -> None:
    body = client.get("/api/coverage/capacity").json()

    assert set(body) >= {
        "reads_last_hour",
        "reads_asked_per_hour",
        "boards",
        "boards_on_time",
        "new_jobs",
        "keeping_up",
        "status_label",
    }

    assert body["new_jobs"]["typical_minutes"] is None


def test_the_recall_route_says_when_nothing_was_checked_yet(client) -> None:
    assert client.get("/api/coverage/recall").json() == {"checked": False}


def test_the_counts_route_adds_up(client) -> None:
    body = client.get("/api/coverage/counts").json()
    assert body["boards"]["total"] == sum(group["count"] for group in body["boards"]["groups"])
    assert body["companies"]["total"] == sum(group["count"] for group in body["companies"]["groups"]) == 1
    assert body["jobs"] == {"open": 0, "passing": 0}


def test_the_schedule_route_answers_with_no_boards(client) -> None:
    body = client.get("/api/coverage/schedule").json()
    assert body["working_boards"] == 0 and body["sites"] == [] and body["due_now"] == 0
