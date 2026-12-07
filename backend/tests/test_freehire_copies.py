"""FreeHire's Workday postings read as copies (adapters/freehire_copies.py), owner 2026-12-07.

Every company, board and posting here is made up.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.adapters import freehire_copies
from backend.app.adapters.freehire_copies import (
    FreehireRefused,
    display_company,
    employer_link,
    fetch_freehire_copies,
)
from backend.app.coverage.companies import MULTI_EMPLOYER_SOURCES
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.recall import FEED_SOURCES
from backend.app.db.models import Base, JobRecord, JobSourceRecord
from backend.app.scheduling import dispatcher as dispatcher_module
from backend.app.scheduling.types import SourceDefinition, SourceType

ROBOTS = "User-agent: *\nAllow: /\nDisallow: /api/v1/go/\n"


def item(external_id: str, title: str, company: str = "contoso", **extra) -> dict:
    return {
        "source": "workday",
        "external_id": external_id,
        "url": "",
        "apply_url": "https://freehire.me/api/v1/go/never-opened?src=web",
        "title": title,
        "company": company,
        "company_slug": extra.pop("company_slug", company.lower()),
        "location": extra.pop("location", "Chicago"),
        "countries": extra.pop("countries", ["us"]),
        "remote": extra.pop("remote", False),
        "work_mode": extra.pop("work_mode", "hybrid"),
        "description": extra.pop("description", "<p>Build services.</p><ul><li>0 to 2 years</li></ul>"),
        "posted_at": extra.pop("posted_at", "2026-12-04T00:00:00Z"),
        **extra,
    }


def transport(pages: list[list[dict]], *, total: int | None = None, robots: tuple[int, str] = (200, ROBOTS),
              seen: list[httpx.Request] | None = None, answer: httpx.Response | None = None) -> httpx.MockTransport:
    count = total if total is not None else sum(len(page) for page in pages)

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(robots[0], text=robots[1])
        if answer is not None:
            return answer
        query = parse_qs(urlsplit(str(request.url)).query)
        offset = int(query["offset"][0])
        page = pages[offset // 100] if offset // 100 < len(pages) else []
        return httpx.Response(200, json={"data": page, "meta": {"total": count, "limit": 100, "offset": offset}},
                              headers={"x-ratelimit-limit": "300", "x-ratelimit-remaining": "290", "x-ratelimit-reset": "60"})

    return httpx.MockTransport(handle)


def everything(title: str, company: str) -> bool:
    return True


def test_the_employer_link_is_spelled_from_freehires_identifier() -> None:
    assert employer_link("contoso.wd5.myworkdayjobs.com/ContosoCareers:/job/Chicago/Software-Engineer_REQ1") == (
        "https://contoso.wd5.myworkdayjobs.com/ContosoCareers/job/Chicago/Software-Engineer_REQ1"
    )
    assert employer_link("Contoso.WD1.myworkdayjobs.com/External:/job/Remote/Data-Engineer_R-77") == (
        "https://contoso.wd1.myworkdayjobs.com/External/job/Remote/Data-Engineer_R-77"
    )
    for bad in (
        "boards.greenhouse.io/contoso:4001",
        "contoso.wd5.myworkdayjobs.com/External:/details/x",
        "contoso.wd5.myworkdayjobs.com:/job/x",
        "contoso.example/External:/job/x",
        "contoso.wd5.myworkdayjobs.com/External/job/x",
        "contoso.wd5.myworkdayjobs.com/External:/job/x?y=1",
    ):
        assert employer_link(bad) is None, bad


def test_a_tenant_slug_becomes_words_and_a_real_name_stays() -> None:
    assert display_company({"company": "Fabrikam Labs", "company_slug": "fabrikam-labs"}) == "Fabrikam Labs"
    assert display_company({"company": "Northwind", "company_slug": "northwind"}) == "Northwind"
    assert display_company({"company": "earlywind", "company_slug": "early-wind"}) == "Early Wind"
    assert display_company({"company": "tailspin", "company_slug": ""}) == "Tailspin"


def test_copies_keep_what_could_pass_on_boards_ace_does_not_read_and_does_not_hold() -> None:
    page = [
        item("contoso.wd5.myworkdayjobs.com/ContosoCareers:/job/Chicago/Software-Engineer_REQ1", "Software Engineer"),
        item("contoso.wd5.myworkdayjobs.com/ContosoCareers:/job/Chicago/Payroll-Clerk_REQ2", "Payroll Clerk"),
        item("fabrikam.wd1.myworkdayjobs.com/External:/job/Austin/Data-Engineer_R-9", "Data Engineer",
             company="Fabrikam Labs", location="Austin, TX", remote=True),
        item("northwind.wd3.myworkdayjobs.com/Jobs:/job/Remote/ML-Engineer_JR5", "ML Engineer", company="northwind"),
        item("tailspin.wd12.myworkdayjobs.com/Careers:/job/Denver/Backend-Engineer_JR8", "Backend Engineer",
             company="tailspin"),
        item("boards.greenhouse.io/contoso:4001", "Software Engineer"),
    ]
    asked_held: dict = {}

    def held(candidates):
        asked_held.update(candidates)
        return {key for key, (board, requisitions) in candidates.items() if board.lower().startswith("tailspin")}

    copies, stats = fetch_freehire_copies(
        could_pass=lambda title, company: "Clerk" not in title,
        read_directly=lambda url: "northwind" in url,
        held=held,
        names=lambda: {"fabrikam/external": "Fabrikam"},
        client=httpx.Client(transport=transport([page])),
        pause=lambda seconds: None,
    )

    assert (stats.postings, stats.unlinked, stats.could_pass, stats.read_directly, stats.held, stats.copies) == (
        6, 1, 4, 1, 1, 2
    )
    assert stats.complete
    assert set(asked_held) == {
        "contoso.wd5.myworkdayjobs.com/ContosoCareers:/job/Chicago/Software-Engineer_REQ1",
        "fabrikam.wd1.myworkdayjobs.com/External:/job/Austin/Data-Engineer_R-9",
        "tailspin.wd12.myworkdayjobs.com/Careers:/job/Denver/Backend-Engineer_JR8",
    }
    by_title = {copy.title: copy for copy in copies}
    contoso = by_title["Software Engineer"]
    assert contoso.source == "freehire"
    assert contoso.company == "Contoso"
    assert contoso.official_url == "https://contoso.wd5.myworkdayjobs.com/ContosoCareers/job/Chicago/Software-Engineer_REQ1"
    assert contoso.location == "Chicago, United States"
    assert contoso.employment_type == "full-time"
    assert contoso.posted_at == datetime(2026, 12, 4, tzinfo=timezone.utc)
    assert "0 to 2 years" in contoso.description and "<" not in contoso.description
    assert contoso.requisition_id == "req1"
    fabrikam = by_title["Data Engineer"]
    assert fabrikam.company == "Fabrikam"  # ACE's own name for a board it holds
    assert fabrikam.location == "Austin, TX, United States (Remote)"
    assert all("freehire.me" not in copy.official_url for copy in copies)


def test_the_read_pages_politely_and_asks_only_for_us_full_time_software_on_workday() -> None:
    first = [item(f"contoso.wd5.myworkdayjobs.com/C:/job/X/Software-Engineer_R{n}", "Software Engineer")
             for n in range(100)]
    second = [item(f"contoso.wd5.myworkdayjobs.com/C:/job/X/Software-Engineer_R{n}", "Software Engineer")
              for n in range(100, 130)]
    seen: list[httpx.Request] = []
    pauses: list[float] = []

    copies, stats = fetch_freehire_copies(
        could_pass=everything,
        client=httpx.Client(transport=transport([first, second], seen=seen)),
        pause=pauses.append,
    )

    assert len(copies) == 130 and stats.requests == 2 and stats.complete
    assert [request.url.path for request in seen] == ["/robots.txt", "/api/v1/jobs/search", "/api/v1/jobs/search"]
    query = parse_qs(urlsplit(str(seen[1].url)).query)
    assert query["source"] == ["workday"] and query["countries"] == ["US"]
    assert query["employment_type"] == ["full_time"] and query["open_within_days"] == ["14"]
    assert "software_engineering" in query["category"][0]
    assert all(request.headers["User-Agent"].startswith("ACE/0.1 ") for request in seen[1:])
    assert pauses == [1.0]


def test_a_read_past_the_cap_is_kept_but_closes_nothing(monkeypatch) -> None:
    monkeypatch.setattr(freehire_copies, "MAX_POSTINGS", 100)
    page = [item(f"contoso.wd5.myworkdayjobs.com/C:/job/X/Engineer_R{n}", "Software Engineer") for n in range(100)]

    copies, stats = fetch_freehire_copies(
        could_pass=everything,
        client=httpx.Client(transport=transport([page, page], total=250)),
        pause=lambda seconds: None,
    )

    assert len(copies) == 100 and not stats.complete


@pytest.mark.parametrize("status", [401, 403, 405, 429])
def test_a_refusal_raises_like_any_board_read(status) -> None:
    with pytest.raises(httpx.HTTPStatusError):
        fetch_freehire_copies(
            could_pass=everything,
            client=httpx.Client(transport=transport([], answer=httpx.Response(status, text="no"))),
            pause=lambda seconds: None,
        )


def test_a_challenge_or_a_robots_refusal_reads_nothing() -> None:
    with pytest.raises(FreehireRefused):
        fetch_freehire_copies(
            could_pass=everything,
            client=httpx.Client(transport=transport(
                [], answer=httpx.Response(200, json={"data": []}, headers={"cf-mitigated": "challenge"}))),
            pause=lambda seconds: None,
        )
    seen: list[httpx.Request] = []
    with pytest.raises(FreehireRefused):
        fetch_freehire_copies(
            could_pass=everything,
            client=httpx.Client(transport=transport([], robots=(200, "User-agent: ace\nDisallow: /api/\n"), seen=seen)),
            pause=lambda seconds: None,
        )
    assert [request.url.path for request in seen] == ["/robots.txt"]
    with pytest.raises(FreehireRefused):
        fetch_freehire_copies(
            could_pass=everything,
            client=httpx.Client(transport=transport([], robots=(503, ""))),
            pause=lambda seconds: None,
        )


def test_a_filter_freehire_ignores_stops_the_read() -> None:
    answer = httpx.Response(200, json={"data": [], "meta": {"total": 108000, "ignored_params": ["category"]}})
    with pytest.raises(ValueError):
        fetch_freehire_copies(
            could_pass=everything,
            client=httpx.Client(transport=transport([], answer=answer)),
            pause=lambda seconds: None,
        )


def test_the_dispatcher_reads_freehire_as_a_copy_list_never_as_coverage() -> None:
    calls: dict = {}

    def fetcher(**kwargs):
        calls.update(kwargs)
        return [], freehire_copies.CopyStats(complete=False)

    fetch = dispatcher_module.FreehireCopiesSourceFetcher(
        fetcher=fetcher,
        read_directly_factory=lambda: (lambda url: False),
        held=lambda candidates: set(),
        names=lambda: {},
    )
    snapshot = fetch(SourceDefinition(SourceType.FREEHIRE, "workday", "FreeHire Workday copies"))

    assert snapshot.complete is False and snapshot.jobs == ()
    assert callable(calls["could_pass"]) and callable(calls["read_directly"])
    with pytest.raises(ValueError):
        fetch(SourceDefinition(SourceType.SIMPLIFY, "new-grad", "Simplify"))

    assert "freehire" in MULTI_EMPLOYER_SOURCES and "freehire" in FEED_SOURCES
    [target] = read_targets("freehire", "workday", None)
    assert target.host == "freehire.me" and target.paths == ("/api/v1/jobs/search",)


@pytest.fixture(name="sessions")
def fixture_sessions(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session)
    monkeypatch.setattr("backend.app.db.session.SessionLocal", factory)
    return factory


def stored(session: Session, source: str, account: str, external_id: str, url: str, *, active: bool = True) -> None:
    session.add(
        JobRecord(
            source=source,
            source_account=account,
            company="Contoso",
            external_id=external_id,
            title="Software Engineer",
            location="Chicago, IL",
            description="",
            official_url=url,
            content_hash="x",
            is_active=active,
        )
    )


def test_ace_knows_which_copies_it_already_holds_by_board_and_requisition(sessions) -> None:
    with sessions() as session:
        session.add(JobSourceRecord(source_type="workday", source_account="contoso/ContosoCareers",
                                    company_name="Contoso", enabled=True, poll_interval_seconds=900))
        stored(session, "workday", "contoso/ContosoCareers", "/job/Chicago/Software-Engineer_REQ1",
               "https://contoso.wd5.myworkdayjobs.com/ContosoCareers/job/Chicago/Software-Engineer_REQ1")
        stored(session, "workday", "contoso/ContosoCareers", "/job/Chicago/Software-Engineer_REQ2",
               "https://contoso.wd5.myworkdayjobs.com/ContosoCareers/job/Chicago/Software-Engineer_REQ2", active=False)
        stored(session, "simplify", "new-grad", "simplify-1",
               "https://fabrikam.wd1.myworkdayjobs.com/External/job/Austin/Data-Engineer_R-9")
        stored(session, "zapply", "new-grad-swe", "zapply-1",
               "https://zapply.jobs/l/d/workday-tailspin-careers-JR8")
        session.commit()

    candidates = {
        "a": ("contoso/ContosoCareers", {"req1"}),
        "b": ("contoso/ContosoCareers", {"req2"}),
        "c": ("fabrikam/External", {"r-9"}),
        "d": ("tailspin/Careers", {"jr8"}),
        "e": ("northwind/Jobs", {"jr5"}),
    }

    assert dispatcher_module._held_workday_requisitions(candidates) == {"a", "c", "d"}
    assert dispatcher_module._workday_board_names() == {"contoso/contosocareers": "Contoso"}

