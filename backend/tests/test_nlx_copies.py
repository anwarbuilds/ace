"""NLx's newest software postings read as copies (adapters/nlx_copies.py), owner 2026-12-12.

Every company, posting, identifier and place here is made up.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.adapters import nlx_copies
from backend.app.adapters.nlx_copies import (
    NlxRefused,
    company_keys,
    fetch_nlx_copies,
    job_page,
    same_company,
)
from backend.app.coverage.companies import MULTI_EMPLOYER_SOURCES
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.recall import FEED_SOURCES
from backend.app.db.models import Base, JobRecord, JobSourceRecord, SourceState
from backend.app.discovery.detector import detect_source_from_url
from backend.app.scheduling import dispatcher as dispatcher_module
from backend.app.scheduling.types import SourceDefinition, SourceType

NOW = datetime(2026, 12, 13, 6, 0, tzinfo=timezone.utc)

GUIDS = iter(f"{n:032X}" for n in range(1, 10_000))


def item(title: str, *, company: str = "Contoso", day: str = "2026-12-13", reqid: str = "R100", buid: int = 7001,
         place: str = "Plano, TX", country: str = "USA", guid: str | None = None, **extra) -> dict:
    return {
        "guid": guid or next(GUIDS),
        "buid": buid,
        "reqid": reqid,
        "title_exact": title,
        "company_exact": company,
        "location_exact": place,
        "country_short_exact": country,
        "country_exact": "United States" if country == "USA" else "Canada",
        "salted_date": f"{day}T12:00:00.000Z",
        "date_new": f"{day}T01:13:11Z",
        "description": extra.pop("description", "Build services. 0 to 2 years."),
        **extra,
    }


def transport(pages: list[list[dict]], *, robots: tuple[int, str] = (404, '{"errors":"not found"}'),
              seen: list[httpx.Request] | None = None, answer: httpx.Response | None = None,
              sort: str = "date", echo_page: bool = True, timeouts: int = 0,
              server_errors: list[int] | None = None) -> httpx.MockTransport:
    left = {"timeouts": timeouts}
    errors = list(server_errors or [])

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(robots[0], text=robots[1])
        if left["timeouts"]:
            left["timeouts"] -= 1
            raise httpx.ReadTimeout("slow", request=request)
        if errors:
            return httpx.Response(errors.pop(0), text="<html>Gateway Time-out</html>")
        if answer is not None:
            return answer
        page = int(parse_qs(urlsplit(str(request.url)).query)["page"][0])
        jobs = pages[page - 1] if page - 1 < len(pages) else []
        return httpx.Response(200, json={
            "jobs": jobs,
            "meta": {"sort": {"active": sort, "options": ["relevance"]}},
            "pagination": {"page": float(page if echo_page else 1), "page_size": 15,
                           "has_more_pages": page < len(pages), "total": sum(len(p) for p in pages)},
        })

    return httpx.MockTransport(handle)


def everything(title: str, company: str) -> bool:
    return True


def software_only(title: str, company: str) -> bool:
    return "engineer" in title.lower() or "developer" in title.lower()


def read(pages, *, full=False, now=NOW, **kwargs):
    client = kwargs.pop("client", None) or httpx.Client(transport=transport(pages, **kwargs.pop("transport", {})))
    kwargs.setdefault("could_pass", software_only)
    kwargs.setdefault("pause", lambda seconds: None)
    return fetch_nlx_copies(full=full, now=now, client=client, **kwargs)


def test_the_link_is_nlxs_own_job_page_and_never_a_platform_board() -> None:
    assert job_page("57965b42722d4a89b23b687ca5de578d") == "https://usnlx.com/57965B42722D4A89B23B687CA5DE578D/job/"
    for bad in ("", "not-a-guid", "57965B42722D4A89B23B687CA5DE578", "../../57965B42722D4A89B23B687CA5DE578D"):
        assert job_page(bad) is None, bad
    assert detect_source_from_url("https://usnlx.com/57965B42722D4A89B23B687CA5DE578D/job/") is None


def test_one_company_written_two_ways_is_one_company_and_a_longer_name_is_not() -> None:
    assert same_company("Contoso Systems, Inc.", "Contoso")
    assert same_company("Contoso Technologies", "contoso")
    assert same_company("Fabrikam International", "Fabrikam")
    assert not same_company("Contoso Bank", "Contoso")
    assert not same_company("", "Contoso")
    assert "contoso" in company_keys("Contoso Technology Group, LLC")


@pytest.mark.parametrize("title", [
    "Data Scientist I", "Data Science Associate", "Decision Scientist",
    "Applied Scientist", "Analytics Engineer", "ETL Developer",
])
def test_search_requests_approved_data_roles_before_the_gate_judges_them(title: str) -> None:
    """A search cannot return a role whose title ACE never asks NLx for."""
    def search(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        query = parse_qs(urlsplit(str(request.url)).query)["q"][0]
        phrases = re.findall(r'title:"([^"]+)"', query)
        matches = any(phrase in title.lower() for phrase in phrases)
        return httpx.Response(200, json={
            "jobs": [item(title)] if matches else [],
            "meta": {"sort": {"active": "date"}},
            "pagination": {"page": 1, "has_more_pages": False},
        })

    copies, stats = read(
        [], client=httpx.Client(transport=httpx.MockTransport(search)),
        could_pass=dispatcher_module._copy_title_could_pass("nlx"),
    )

    assert [job.title for job in copies] == [title]
    assert stats.copies == 1 and stats.complete is False


def test_an_hourly_read_keeps_todays_software_roles_and_closes_nothing() -> None:
    seen: list[httpx.Request] = []
    pages = [
        [
            item("Software Engineer", reqid="R1", place="Plano, TX"),
            item("Software Engineer", reqid="R1", place="McLean, VA"),
            item("Software Engineer", reqid="R1", place="Plano, TX"),
            item("Payroll Clerk", reqid="R2"),
            item("Data Engineer", company="Fabrikam", buid=7002, reqid="D9", country="CAN", place="Toronto, ON"),
            item("Backend Developer", company="Fabrikam", buid=7002, reqid="", guid="ABCDEF0123456789ABCDEF0123456789"),
        ],
        [
            item("ML Engineer", company="Northwind", buid=7003, reqid="N5"),
            item("Software Engineer II", company="Tailspin", buid=7004, reqid="T1", day="2026-12-12"),
            item("Software Engineer III", company="Tailspin", buid=7004, reqid="T2", day="2026-12-12"),
        ],
        [item("Never Asked For", company="Litware", buid=7005, reqid="L1", day="2026-12-11")],
    ]

    copies, stats = read(pages, transport={"seen": seen})

    by_key = {job.external_id: job for job in copies}
    assert sorted(by_key) == ["7001:R1", "7003:N5", "guid:ABCDEF0123456789ABCDEF0123456789"]
    first = by_key["7001:R1"]
    assert first.source == "nlx" and first.company == "Contoso" and first.requisition_id == "R1"
    assert first.location == "Plano, TX; McLean, VA, United States"
    assert first.official_url.startswith("https://usnlx.com/") and first.official_url.endswith("/job/")
    assert first.posted_at == datetime(2026, 12, 13, 1, 13, 11, tzinfo=timezone.utc)
    assert by_key["guid:ABCDEF0123456789ABCDEF0123456789"].requisition_id is None
    # Six in the morning: today began more than two hours ago, so yesterday's block is not read.
    assert stats.complete is False and stats.full is False
    assert stats.pages == 2 and stats.abroad == 1 and stats.copies == 3 and stats.oldest_day == "2026-12-13"
    assert len(seen) == 3  # robots, then two pages; the page holding yesterday ends the read

    [robots, search, *_] = seen
    assert robots.url.host == "prod-search-api.jobsyn.org" and robots.url.path == "/robots.txt"
    query = parse_qs(urlsplit(str(search.url)).query)
    assert query["sort"] == ["date"] and query["location"] == ["United States"] and query["page"] == ["1"]
    assert query["q"][0].startswith('title:"software engineer" OR title:"software developer"')
    assert search.headers["X-Origin"] == "usnlx.com" and search.headers["User-Agent"].startswith("ACE/")


def test_just_after_midnight_the_hourly_read_takes_yesterdays_last_postings_too() -> None:
    pages = [
        [item("Software Engineer", reqid="A1")],
        [item("Software Engineer", company="Tailspin", buid=7004, reqid="T1", day="2026-12-12")],
        [item("Software Engineer", company="Litware", buid=7005, reqid="L1", day="2026-12-11")],
    ]

    copies, stats = read(pages, now=datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc))

    assert sorted(job.external_id for job in copies) == ["7001:A1", "7004:T1"]
    assert stats.complete is False


def test_the_daily_read_reaches_back_three_days_and_is_whole() -> None:
    pages = [
        [item("Software Engineer", reqid="A1")],
        [item("Software Engineer", company="Tailspin", buid=7004, reqid="T1", day="2026-12-11")],
        [item("Software Engineer", company="Litware", buid=7005, reqid="L1", day="2026-12-10")],
    ]

    copies, stats = read(pages, full=True)

    assert sorted(job.external_id for job in copies) == ["7001:A1", "7004:T1"]
    assert stats.complete is True and stats.full is True and stats.oldest_day == "2026-12-11"


def test_the_last_page_ends_a_whole_read_and_a_read_past_the_cap_closes_nothing(monkeypatch) -> None:
    pages = [[item("Software Engineer", reqid=f"R{n}")] for n in range(4)]

    _copies, stats = read(pages, full=True)
    assert stats.complete is True and stats.pages == 4

    monkeypatch.setattr(nlx_copies, "FULL_MAX_PAGES", 2)
    copies, stats = read(pages, full=True)
    assert stats.complete is False and stats.pages == 2 and len(copies) == 2


def test_employers_ace_reads_itself_and_postings_ace_holds_are_not_copied() -> None:
    pages = [[
        item("Software Engineer", reqid="R1"),
        item("Software Engineer", company="Fabrikam Systems, Inc.", buid=7002, reqid="F1"),
        item("Software Engineer", company="Northwind", buid=7003, reqid="N1"),
    ]]
    asked: dict = {}

    def held(candidates):
        asked.update(candidates)
        return {"7003:N1"}

    copies, stats = read(
        pages,
        read_directly=lambda company: company == "Contoso",
        held=held,
        ace_name=lambda company: "Fabrikam" if same_company(company, "Fabrikam") else None,
    )

    assert [(job.external_id, job.company) for job in copies] == [("7002:F1", "Fabrikam")]
    assert asked == {"7002:F1": ("Fabrikam", "F1", "Software Engineer"),
                     "7003:N1": ("Northwind", "N1", "Software Engineer")}
    assert stats.read_directly == 1 and stats.held == 1 and stats.could_pass == 3


@pytest.mark.parametrize("status", [401, 403, 405, 429])
def test_a_refusal_raises_like_any_board_read(status) -> None:
    with pytest.raises(httpx.HTTPStatusError):
        read([[item("Software Engineer")]], transport={"answer": httpx.Response(status)})


def test_a_challenge_or_a_robots_refusal_reads_nothing() -> None:
    challenge = httpx.Response(200, headers={"cf-mitigated": "challenge"}, text="<html></html>")
    with pytest.raises(NlxRefused):
        read([[item("Software Engineer")]], transport={"answer": challenge})

    seen: list[httpx.Request] = []
    with pytest.raises(NlxRefused):
        read([[item("Software Engineer")]],
             transport={"robots": (200, "User-agent: *\nDisallow: /api/\n"), "seen": seen})
    assert [request.url.path for request in seen] == ["/robots.txt"]

    with pytest.raises(NlxRefused):
        read([[item("Software Engineer")]], transport={"robots": (503, "")})


def test_robots_rules_that_allow_the_search_let_it_read() -> None:
    copies, _stats = read([[item("Software Engineer")]],
                          transport={"robots": (200, "User-agent: *\nDisallow: /*feeds/\nAllow: /\n")})
    assert len(copies) == 1


def test_an_answer_out_of_order_or_on_the_wrong_page_stops_the_read() -> None:
    with pytest.raises(ValueError, match="sort"):
        read([[item("Software Engineer")]], transport={"sort": "relevance"})
    with pytest.raises(ValueError, match="page"):
        read([[item("Software Engineer", reqid="A")], [item("Software Engineer", reqid="B")]],
             transport={"echo_page": False})


def test_a_slow_answer_is_asked_again_at_most_twice() -> None:
    waits: list[float] = []
    copies, stats = read([[item("Software Engineer")]], transport={"timeouts": 2}, pause=waits.append)
    assert len(copies) == 1 and stats.requests == 3 and stats.retries == 2 and waits == [5.0, 15.0]

    with pytest.raises(httpx.TimeoutException):
        read([[item("Software Engineer")]], transport={"timeouts": 3})


def test_a_gateway_error_is_asked_again_and_three_stop_the_read() -> None:
    copies, stats = read([[item("Software Engineer")]], transport={"server_errors": [504]})
    assert len(copies) == 1 and stats.requests == 2 and stats.retries == 1

    copies, stats = read([[item("Software Engineer")]], transport={"server_errors": [502, 503]})
    assert len(copies) == 1 and stats.requests == 3

    with pytest.raises(httpx.HTTPStatusError):
        read([[item("Software Engineer")]], transport={"server_errors": [504, 504, 504]})


def test_a_refusal_is_never_asked_again() -> None:
    seen: list[httpx.Request] = []
    with pytest.raises(httpx.HTTPStatusError):
        read([[item("Software Engineer")]], transport={"answer": httpx.Response(429), "seen": seen})
    assert len(seen) == 2  # robots, then the one search


def test_the_dispatcher_reads_whole_once_a_day_and_never_counts_nlx_as_coverage() -> None:
    calls: list[dict] = []
    moments = iter([NOW, NOW + timedelta(hours=1), NOW + timedelta(hours=25)])
    results = iter([
        ([], nlx_copies.CopyStats(full=True, complete=True)),
        ([], nlx_copies.CopyStats()),
        ([], nlx_copies.CopyStats(full=True, complete=True)),
    ])

    def fetcher(**kwargs):
        calls.append(kwargs)
        return next(results)

    fetch = dispatcher_module.NlxCopiesSourceFetcher(
        fetcher=fetcher,
        clock=lambda: next(moments),
        read_directly_factory=lambda: (lambda company: False),
        held=lambda candidates: set(),
        names_factory=lambda: (lambda company: None),
    )
    definition = SourceDefinition(SourceType.NLX, "usnlx.com", "NLx copies")
    snapshots = [fetch(definition) for _ in range(3)]

    assert [call["full"] for call in calls] == [True, False, True]
    assert all(callable(call["could_pass"]) and callable(call["read_directly"]) and callable(call["ace_name"])
               for call in calls)
    # Nothing new to keep is "unchanged", never an empty answer that would count as a failure.
    assert all(snapshot.unchanged and snapshot.jobs == () for snapshot in snapshots)
    assert [snapshot.complete for snapshot in snapshots] == [True, False, True]
    with pytest.raises(ValueError):
        fetch(SourceDefinition(SourceType.FREEHIRE, "workday", "FreeHire"))

    assert "nlx" in MULTI_EMPLOYER_SOURCES and "nlx" in FEED_SOURCES
    [target] = read_targets("nlx", "usnlx.com", None)
    assert target.host == "prod-search-api.jobsyn.org" and target.paths == ("/api/v1/solr/search",)


def test_a_whole_read_that_fails_is_tried_again_at_the_next_hour() -> None:
    calls: list[bool] = []
    results = iter([nlx_copies.CopyStats(full=True, complete=False), nlx_copies.CopyStats(full=True, complete=True),
                    nlx_copies.CopyStats()])

    def fetcher(**kwargs):
        calls.append(kwargs["full"])
        return [], next(results)

    fetch = dispatcher_module.NlxCopiesSourceFetcher(fetcher=fetcher, clock=lambda: NOW)
    definition = SourceDefinition(SourceType.NLX, "usnlx.com", "NLx copies")
    for _ in range(3):
        fetch(definition)

    assert calls == [True, True, False]


@pytest.fixture(name="sessions")
def fixture_sessions(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session)
    monkeypatch.setattr("backend.app.db.session.SessionLocal", factory)
    return factory


def stored(session: Session, source: str, account: str, external_id: str, *, company: str = "Contoso",
           title: str = "Software Engineer", requisition: str | None = None, active: bool = True) -> None:
    session.add(
        JobRecord(
            source=source,
            source_account=account,
            company=company,
            external_id=external_id,
            requisition_id=requisition,
            title=title,
            location="Plano, TX",
            description="",
            official_url="https://example.invalid/posting",
            content_hash="x",
            is_active=active,
        )
    )


def board(session: Session, source_type: str, account: str, company: str, *, read_at: datetime | None,
          enabled: bool = True) -> None:
    session.add(JobSourceRecord(source_type=source_type, source_account=account, company_name=company,
                                enabled=enabled, poll_interval_seconds=900))
    if read_at is not None:
        session.add(SourceState(source=source_type, source_account=account, last_success_at=read_at))


def test_ace_knows_which_nlx_postings_it_holds_by_requisition_and_by_title_only_without_one(sessions) -> None:
    with sessions() as session:
        stored(session, "workday", "contoso/External", "/job/Plano-TX/Software-Engineer_R1")
        stored(session, "workday", "contoso/External", "/job/Plano-TX/Software-Engineer_R2", active=False)
        stored(session, "greenhouse", "fabrikam", "4001", company="Fabrikam", title="Backend Engineer")
        stored(session, "lever", "northwind", "abc", company="Northwind", title="Software  engineer, Platform")
        stored(session, "nlx", "usnlx.com", "7009:Z1", company="Tailspin")
        stored(session, "simplify", "new-grad", "s-1", company="Litware", requisition="LW-7")
        session.commit()

    candidates = {
        "a": ("Contoso", "R1", "Software Engineer I"),
        "b": ("Contoso", "R2", "Software Engineer II"),
        "c": ("Fabrikam", "4001", "Software Engineer"),
        "d": ("Northwind", "", "Software Engineer, Platform"),
        "h": ("Northwind", "N8", "Software Engineer, Platform"),
        "i": ("Contoso", "R9", "Software Engineer"),
        "e": ("Tailspin", "Z1", "Software Engineer"),
        "f": ("Litware", "lw-7", "Data Engineer"),
        "g": ("Contoso Bank", "R1", "Software Engineer"),
    }

    assert dispatcher_module._held_nlx_postings(candidates) == {"a", "c", "d", "f"}
    assert dispatcher_module._held_nlx_postings({}) == set()


def test_a_board_read_in_the_last_six_hours_is_read_directly_and_a_stopped_one_is_not(sessions) -> None:
    now = datetime(2026, 12, 13, 6, 0, tzinfo=timezone.utc)
    with sessions() as session:
        board(session, "greenhouse", "contoso", "Contoso", read_at=now - timedelta(hours=1))
        board(session, "workday", "fabrikam/External", "Fabrikam", read_at=now - timedelta(days=11))
        board(session, "lever", "northwind", "Northwind", read_at=now - timedelta(minutes=5), enabled=False)
        board(session, "freehire", "workday", "Tailspin", read_at=now - timedelta(minutes=5))
        session.commit()

    read_directly = dispatcher_module._nlx_read_directly(now=lambda: now)
    assert read_directly("Contoso Systems, Inc.") is True
    assert read_directly("Fabrikam") is False
    assert read_directly("Northwind") is False
    assert read_directly("Tailspin") is False

    ace_name = dispatcher_module._nlx_ace_names()
    assert ace_name("Contoso Systems, Inc.") == "Contoso"
    assert ace_name("Fabrikam International") == "Fabrikam"
    assert ace_name("Northwind") is None and ace_name("Tailspin") is None
