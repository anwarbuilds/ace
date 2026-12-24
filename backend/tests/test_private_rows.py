"""One person never sees or changes another person's private rows.

Every private table gets one owner row carrying a marker word. A second,
invited person then calls every route ACE has. The marker must never come
back, and the owner's rows must be unchanged afterwards. Fictional data.
"""

from datetime import (
    datetime,
    timezone,
)
from importlib import import_module

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import (
    create_engine,
    delete,
    func,
    select,
    update,
)
from sqlalchemy.orm import (
    Session,
    sessionmaker,
)
from sqlalchemy.pool import StaticPool

from backend.app.api import marks
from backend.app.api.deps import get_session
from backend.app.auth import guard, service
from backend.app.auth.crypto import hash_password
from backend.app.config import get_settings
from backend.app.db import models as m
from backend.app.db.base import Base
from backend.app.db.ownership import (
    NotTheirs,
    PrivateRow,
    act_for,
    people_ids,
    require_person,
)
from backend.tests.test_auth import (
    _app,
    _csrf,
    _login,
    _private_routes,
)

MARKER = "zebracanary"
PASSWORD = "correct horse battery staple"
NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
OWNER, GUEST = 1, 2


def _user(user_id, role):
    return m.UserRecord(
        id=user_id, email=f"{role}@example.com", password_hash=hash_password(PASSWORD),
        role=role, is_active=True, created_at=NOW, password_changed_at=NOW,
    )


def _private_rows():
    """One of everything private, each with id 1 so routes can guess it."""

    word = MARKER
    return [
        m.GmailMessageRecord(id=1, connection_id=1, gmail_id=word, received_at=NOW, sender=word, subject=word,
                             snippet=word, classification="interview", decision="review", decision_reason=word,
                             selected_application_key="external:1", candidate_keys=[], parser_version="15"),
        m.JobMarkRecord(job_id=1, is_saved=True, applied_at=NOW, application_status="interviewing", status_note=word),
        m.ExternalApplicationRecord(id=1, company=word, title=word, match_key=word, applied_at=NOW,
                                    application_status="applied"),
        m.ApplicationEventRecord(id=1, application_key="job:1", kind="interview", actor="owner", reason=word,
                                 dedupe_key=word, gmail_message_id=1, occurred_at=NOW),
        m.ApplicationAnswerRecord(id=1, label=word, value=word),
        m.ExtensionAnswerMemoryRecord(id=1, concept=word, question=word, answer=word, answer_type="text"),
        m.HistoryEntryRecord(id=1, kind="work", employer=word, job_title=word),
        m.ResumeRecord(id=1, label=word, filename=word, content_hash=word, raw_text=word, is_active=True),
        m.JobResumeScoreRecord(job_id=1, resume_id=1, score=97, matched_skills=[word], missing_skills=[word]),
        m.ResumeDocumentRecord(id=1, kind="resume", filename=word, media_type="text/plain", size_bytes=1, sha256=word,
                               data=word.encode(), extracted_text=word, parser="text", created_at=NOW),
        m.CareerFactRecord(id=1, kind="skill", title=word, status="verified", origin="user", created_at=NOW,
                           updated_at=NOW),
        m.CareerFactEventRecord(id=1, fact_id=1, action="created", before={"title": word}, at=NOW),
        m.ResumeVersionRecord(id=1, label=word, kind="master", document_id=1, body_text=word, content_hash=word,
                              status="approved", is_primary=True, created_at=NOW),
        m.ResumeAssessmentRecord(id=1, version_id=1, job_source="pasted", job_title=word, job_text_hash=word,
                                 job_text=word, algorithm_version="1", state="scored", confidence="high",
                                 result={"note": word}, created_at=NOW),
    ]


@pytest.fixture(name="factory")
def fixture_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)

    with factory.begin() as session:
        session.add_all([_user(OWNER, "owner"), _user(GUEST, "member")])
        session.add(m.JobRecord(
            id=1, source="greenhouse", source_account="fictional", external_id="1", company="Fictional Works",
            title="Software Engineer", location="Denver, CO", description="Python", official_url="https://example.com/1",
            content_hash="a" * 64, first_seen_at=NOW, last_seen_at=NOW, is_active=True,
        ))
        session.flush()
        session.add(m.JobEvaluationRecord(
            job_id=1, eligibility_status="PASS", role_family="SOFTWARE_ENGINEERING", role_priority=1,
            rule_version="test", reason_codes=[], reasons=[], content_hash="a" * 64, evaluated_at=NOW,
        ))
        session.flush()
        session.add(m.GmailConnectionRecord(id=1, owner_id=OWNER, email=f"{MARKER}@example.com",
                                            encrypted_refresh_token=b"", scope="x"))

    with factory.begin() as session:
        act_for(session, OWNER)
        for row in _private_rows():
            session.add(row)
            session.flush()

    return factory


@pytest.fixture(name="guest")
def fixture_guest(factory, monkeypatch):
    app = _app(factory, monkeypatch)

    def override():
        # As in production: nothing private until sign-in names the person.
        with factory() as session:
            require_person(session)
            yield session

    app.dependency_overrides[get_session] = override
    client = TestClient(app, raise_server_exceptions=False)
    assert _login(client, "member@example.com", PASSWORD).status_code == 200
    yield client
    get_settings.cache_clear()


def _snapshot(factory):
    out = {}
    with factory() as session:
        act_for(session, OWNER)
        for cls in PrivateRow.__subclasses__():
            columns = cls.__table__.columns
            out[cls.__tablename__] = [
                tuple(getattr(row, c.key) for c in columns) for row in session.scalars(select(cls))
            ]
    return out


def test_the_fixture_fills_every_private_table(factory) -> None:
    filled = _snapshot(factory)
    assert len(filled) == 14
    assert all(len(rows) == 1 for rows in filled.values()), filled


def test_the_migration_covers_exactly_the_private_tables() -> None:
    migration = import_module("backend.migrations.versions.0053_private_rows_per_person")
    assert set(migration.PRIVATE_TABLES) == {cls.__tablename__ for cls in PrivateRow.__subclasses__()}


def test_no_other_table_is_forgotten() -> None:
    """A new table must be sorted here: private, tied to an account, or shared."""

    private = {cls.__tablename__ for cls in PrivateRow.__subclasses__()}
    by_account = {"users", "gmail_connections", "auth_sessions", "api_tokens", "auth_codes", "login_attempts"}
    shared = {
        "jobs", "source_states", "job_sources", "job_evaluations", "poll_sessions", "company_petition_reports",
        "source_probes", "employer_leads", "host_policies", "employer_page_readings", "recall_runs",
    }
    assert set(Base.metadata.tables) == private | by_account | shared


def test_a_second_person_never_reads_the_owners_rows_on_any_route(guest, factory) -> None:
    before = _snapshot(factory)
    answered = 0

    for method, path in list(_private_routes(guest.app)):
        if path == "/api/auth/logout":
            continue
        response = guest.request(method, path, headers=_csrf(guest), json={} if method != "GET" else None)
        assert response.status_code != 500, (method, path, response.text)
        assert MARKER not in response.text, (method, path)
        assert MARKER.encode() not in response.content, (method, path)
        if not guard._member_may(path):
            assert response.status_code == 403, (method, path)
        answered += response.status_code == 200
        if response.status_code == 401:
            # A route such as "sign out everywhere" ended the session.
            assert _login(guest, "member@example.com", PASSWORD).status_code == 200

    assert answered > 25
    assert _snapshot(factory) == before


def test_the_owner_still_reads_their_own(factory, monkeypatch) -> None:
    client = TestClient(_app(factory, monkeypatch))
    assert _login(client, "owner@example.com", PASSWORD).status_code == 200
    for path in ("/api/answers", "/api/history/work", "/api/applications/external", "/api/studio/facts",
                 "/api/export.json", "/api/extension/memory", "/api/studio/documents/1", "/api/inbox/messages/1"):
        assert MARKER in client.get(path).text, path
    get_settings.cache_clear()


def test_two_people_mark_the_same_job_without_touching_each_other(guest, factory) -> None:
    done = guest.put("/api/marks/1", json={"applied": True}, headers=_csrf(guest))
    assert done.status_code == 200, done.text
    assert guest.put("/api/marks/1", json={"applied": False}, headers=_csrf(guest)).status_code == 200

    with factory() as session:
        act_for(session, OWNER)
        assert marks.get_mark(session, job_id=1).application_status == "interviewing"
        assert marks.mark_counts(session)["applied"] == 1

    with factory() as session:
        act_for(session, GUEST)
        assert marks.mark_counts(session)["applied"] == 0


def test_replacing_answers_leaves_the_owners_alone(guest, factory) -> None:
    saved = guest.put("/api/answers", json={"items": [{"label": "Email", "value": "guest@example.com"}]},
                      headers=_csrf(guest))
    assert saved.status_code == 200, saved.text
    assert "guest@example.com" in guest.get("/api/answers").text

    with factory() as session:
        act_for(session, OWNER)
        assert session.scalars(select(m.ApplicationAnswerRecord.value)).all() == [MARKER]


def test_bulk_statements_counts_joins_and_subqueries_are_limited(factory) -> None:
    mark = m.JobMarkRecord

    with factory() as session:
        act_for(session, GUEST)
        assert session.scalar(select(func.count(mark.job_id))) == 0
        assert session.scalar(select(func.count()).select_from(mark)) == 0
        assert session.execute(select(m.JobRecord.id, mark.job_id).outerjoin(mark, mark.job_id == m.JobRecord.id)).all() == [(1, None)]
        assert session.scalars(select(m.JobRecord.id).where(m.JobRecord.id.in_(select(mark.job_id)))).all() == []
        assert session.scalars(select(m.JobRecord.id).where(
            select(mark.job_id).where(mark.job_id == m.JobRecord.id).exists())).all() == []
        assert session.get(m.ResumeRecord, 1) is None
        session.execute(delete(m.ApplicationAnswerRecord))
        session.execute(update(m.ResumeRecord).values(label="taken"))
        session.commit()

    with factory() as session:
        act_for(session, OWNER)
        assert session.scalar(select(func.count(m.ApplicationAnswerRecord.id))) == 1
        assert session.get(m.ResumeRecord, 1).label == MARKER


def test_a_request_that_names_nobody_finds_and_writes_nothing(factory) -> None:
    with factory() as session:
        require_person(session)
        assert session.scalars(select(m.ResumeRecord)).all() == []
        session.add(m.ApplicationAnswerRecord(label="Email", value="x"))
        with pytest.raises(NotTheirs):
            session.flush()


def test_a_row_of_someone_else_cannot_be_written(factory) -> None:
    with factory() as session:
        act_for(session, GUEST)
        session.add(m.ApplicationAnswerRecord(user_id=OWNER, label="Email", value="x"))
        with pytest.raises(NotTheirs):
            session.flush()

    with factory() as session:
        act_for(session, GUEST)
        with pytest.raises(NotTheirs):
            act_for(session, OWNER)


def test_background_work_acts_for_the_owner_and_knows_everyone(factory) -> None:
    with factory() as session:
        assert session.get(m.ResumeRecord, 1).label == MARKER
        assert people_ids(session) == [OWNER, GUEST]
        assert service.owner_exists(session)


def test_an_id_sent_in_the_body_does_not_reach_the_owners_rows(guest, factory) -> None:
    before = _snapshot(factory)
    calls = (
        ("PATCH", "/api/studio/facts/1", {"title": "taken"}),
        ("POST", "/api/studio/versions", {"label": "x", "body_text": "x" * 50, "parent_id": 1}),
        ("POST", "/api/studio/versions/1/primary", {}),
        ("POST", "/api/studio/check", {"version_id": 1, "job_text": "Python " * 40}),
    )
    for method, path, body in calls:
        response = guest.request(method, path, json=body, headers=_csrf(guest))
        assert response.status_code in (400, 404, 422), (path, response.status_code, response.text)
        assert MARKER not in response.text
    assert _snapshot(factory) == before
