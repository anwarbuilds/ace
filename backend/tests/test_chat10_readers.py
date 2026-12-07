"""Chat 10 readers (DIS-09 part 3): ApplicantPro and iSolvedHire, CareerPlug, Trakstar Hire, ApplicantStack, Freshteam,
TriNet Hire and Polymer. Every company, posting and board here is fictional."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from backend.app.adapters import applicantpro, applicantstack, careerplug, freshteam, polymer, trakstar, trinethire
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.identity import read_board_evidence
from backend.app.coverage.probing import BoardRef, board_jobs, careers_page_token
from backend.app.coverage.recall import UNREAD_SITES
from backend.app.discovery.detector import detect_source_from_url
from backend.app.discovery.freehire import BYPASSED, PLATFORMS, board_of
from backend.app.scheduling.dispatcher import build_default_source_dispatcher
from backend.app.scheduling.types import SourceType
from backend.tests import chat10_boards as pages

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
POSTING = pages.jobposting("Software Engineer, New Grad", "Birch Labs")
ENGINEERS = lambda title: "Engineer" in title  # noqa: E731


class MemoryStore:
    def __init__(self):
        self.rows = {}

    def load(self, urls):
        return {url: self.rows[url] for url in urls if url in self.rows}

    def save(self, readings, *, moment):
        self.rows.update({url: (reading, moment) for url, reading in readings.items()})


def serve(routes, asked):
    """A fictional site: the first route whose key the path (with its query) starts with answers."""

    def handler(request):
        target = request.url.raw_path.decode()
        asked.append(target)
        for prefix, body in routes:
            if target.startswith(prefix):
                return httpx.Response(200, text=body)
        return httpx.Response(404, text="")

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def read(fetcher, account, routes, **kwargs):
    asked = []
    jobs = fetcher(source_account=account, company_name="Birch Labs", client=serve(routes, asked),
                   should_fetch_detail=ENGINEERS, store=MemoryStore(), now=lambda: NOW, **kwargs)
    return jobs, asked


# ApplicantPro and iSolvedHire

@pytest.mark.parametrize("host", ["birchlabs.applicantpro.com", "birchlabs.isolvedhire.com"])
def test_applicantpro_lists_by_the_page_settings_and_reads_promising_postings(host):
    jobs, asked = read(applicantpro.fetch_applicantpro_jobs, host, [
        ("/jobs/4100001", POSTING), ("/jobs/", pages.applicantpro_board()), ("/core/jobs/7001?getParams=",
                                                                              pages.applicantpro_list(host))])
    assert [job.external_id for job in jobs] == ["4100001", "4100002"]
    first, second = jobs
    assert first.source == "applicantpro" and first.title == "Software Engineer, New Grad"
    assert first.location == "Seattle, WA" and first.employment_type == "full-time"
    assert first.official_url == f"https://{host}/jobs/4100001"
    assert "bachelor's degree in computer science" in first.description and second.description == ""
    # The board page, its list with the page's own settings, then only the promising posting.
    assert asked[0] == "/jobs/" and asked[1].startswith("/core/jobs/7001?getParams=%7B%22cityUrl%22")
    assert asked[2:] == ["/jobs/4100001"]


def test_applicantpro_page_without_a_list_is_not_a_board():
    with pytest.raises(ValueError, match="not an ApplicantPro board"):
        applicantpro.list_settings("<html><title>Moved</title></html>")
    with pytest.raises(ValueError, match="did not answer a job list"):
        applicantpro.listed("birchlabs.applicantpro.com", {"success": False})


def test_applicantpro_names_its_site_and_keeps_other_countries():
    assert applicantpro.board_name(pages.applicantpro_board("Birch Labs")) == "Birch Labs"
    assert applicantpro.board_name("<title>Job Listings - Cedar Works Jobs</title>") == "Cedar Works"
    [row] = applicantpro.listed("birchlabs.isolvedhire.com", {"success": True, "data": {"jobs": [
        {"id": 7, "title": "Engineer", "city": "Toronto", "abbreviation": "ON", "iso3": "CAN"}]}})
    assert row["location"] == "Toronto, ON, CAN"


# CareerPlug

def test_careerplug_reads_every_page_and_takes_the_place_from_its_label():
    first = pages.careerplug_board(pages.careerplug_row(3600001, "Software Engineer, New Grad", "Seattle, WA"),
                                   following=2)
    second = pages.careerplug_board(pages.careerplug_row(3600002, "Office Coordinator", "Tacoma, WA", "Part Time"))
    jobs, asked = read(careerplug.fetch_careerplug_jobs, "birchlabs", [
        ("/jobs?page=2", second), ("/jobs/3600001", POSTING), ("/jobs", first)])
    assert [job.external_id for job in jobs] == ["3600001", "3600002"]
    assert jobs[0].location == "Seattle, WA" and jobs[0].employment_type == "full-time"
    assert jobs[1].employment_type == "part-time" and jobs[1].description == ""
    assert jobs[0].official_url == "https://birchlabs.careerplug.com/jobs/3600001"
    assert "computer science" in jobs[0].description
    assert asked == ["/jobs", "/jobs?page=2", "/jobs/3600001"]
    assert jobs.complete


def test_careerplug_stops_at_its_page_limit_as_a_partial_read(monkeypatch):
    monkeypatch.setattr(careerplug, "MAX_PAGES", 1)
    board = pages.careerplug_board(pages.careerplug_row(3600001, "Office Coordinator", "Tacoma, WA"), following=2)
    jobs, asked = read(careerplug.fetch_careerplug_jobs, "birchlabs", [("/jobs", board)])
    assert len(jobs) == 1 and not jobs.complete and asked == ["/jobs"]


def test_careerplug_names_its_company_from_the_page_title():
    assert careerplug.board_name("<title>Birch Labs Careers</title>") == "Birch Labs"
    with pytest.raises(ValueError, match="not a CareerPlug board"):
        careerplug.listed("birchlabs", "<html><title>Moved</title></html>")


# Trakstar Hire

def test_trakstar_reads_one_feed_with_whole_descriptions():
    jobs, asked = read(trakstar.fetch_trakstar_jobs, "birchlabs", [("/jobfeeds/birchlabs", pages.trakstar_feed())])
    assert [job.external_id for job in jobs] == ["fk0abcd", "fk0wxyz"]
    first = jobs[0]
    assert first.title == "Software Engineer, New Grad" and first.location == "Seattle, WA"
    assert first.employment_type == "full-time" and first.description == "Build fictional software."
    assert first.official_url == "https://birchlabs.hire.trakstar.com/jobs/fk0abcd/"
    # One request; a posting on another board in the feed is never taken.
    assert asked == ["/jobfeeds/birchlabs"]
    assert trakstar.board_name(pages.trakstar_feed("Birch Labs")) == "Birch Labs"


def test_trakstar_answer_that_is_not_a_feed_is_not_a_read():
    with pytest.raises(ValueError, match="not a Trakstar job feed"):
        trakstar.listed("birchlabs", "<html>Moved</html>")


# ApplicantStack

def test_applicantstack_reads_the_openings_table_by_its_location_column():
    jobs, asked = read(applicantstack.fetch_applicantstack_jobs, "birchlabs", [
        ("/x/openings", pages.applicantstack_board()), ("/x/detail/a2abcdefgh12", POSTING)])
    assert [(job.external_id, job.title, job.location) for job in jobs] == [
        ("a2abcdefgh12", "Software Engineer, New Grad", "Seattle, Washington"),
        ("a2zyxwvuts98", "Office Coordinator", "Remote")]
    assert "computer science" in jobs[0].description and jobs[1].description == ""
    assert asked == ["/x/openings", "/x/detail/a2abcdefgh12"]
    assert applicantstack.board_name(pages.applicantstack_board("Birch Labs")) == "Birch Labs"


# Freshteam

def test_freshteam_reads_its_cards_and_promising_postings():
    jobs, asked = read(freshteam.fetch_freshteam_jobs, "birchlabs", [
        ("/jobs/AbCdEf123456", POSTING), ("/jobs", pages.freshteam_board())])
    assert [(job.external_id, job.location) for job in jobs] == [
        ("AbCdEf123456", "Seattle, Washington"), ("ZyXwVu654321", "Tacoma, Washington")]
    assert jobs[0].official_url == "https://birchlabs.freshteam.com/jobs/AbCdEf123456/software-engineer-new-grad"
    assert "computer science" in jobs[0].description
    assert asked == ["/jobs", "/jobs/AbCdEf123456/software-engineer-new-grad"]


def test_freshteam_board_is_named_by_its_postings():
    def text(url, **kwargs):
        return POSTING if "/jobs/AbCdEf123456" in url else pages.freshteam_board()

    found = read_board_evidence("freshteam", "birchlabs", fetch_text=text)
    assert found.employers == ("Birch Labs",) and not found.unavailable


# TriNet Hire

def test_trinethire_reads_its_table_and_the_description_block():
    jobs, asked = read(trinethire.fetch_trinethire_jobs, "40001-birch-labs", [
        ("/companies/40001-birch-labs/jobs/50001", pages.trinethire_posting()),
        ("/companies/40001-birch-labs/jobs", pages.trinethire_board())])
    assert [(job.external_id, job.location, job.employment_type) for job in jobs] == [
        ("50001", "Seattle, WA", "full-time"), ("50002", "Remote", "part-time")]
    assert jobs[0].official_url == ("https://app.trinethire.com/companies/40001-birch-labs/jobs/"
                                    "50001-software-engineer-new-grad")
    assert "computer science" in jobs[0].description and "Apply" not in jobs[0].description
    assert asked == ["/companies/40001-birch-labs/jobs", "/companies/40001-birch-labs/jobs/50001-software-engineer-new-grad"]
    assert trinethire.board_name(pages.trinethire_board("Birch Labs")) == "Birch Labs"


# Polymer

def test_polymer_reads_its_list_and_names_its_company():
    jobs, asked = read(polymer.fetch_polymer_jobs, "birchlabs", [
        ("/birchlabs/40001", POSTING), ("/birchlabs", pages.polymer_board())])
    assert [(job.external_id, job.location, job.employment_type) for job in jobs] == [
        ("40001", "Seattle, WA", "full-time"), ("40002", "Remote", "part-time")]
    assert jobs[0].official_url == "https://jobs.polymer.co/birchlabs/40001"
    assert asked == ["/birchlabs", "/birchlabs/40001"]
    assert polymer.board_name(pages.polymer_board("Birch Labs")) == "Birch Labs"


# Links, robots, FreeHire, name search and the scheduler

@pytest.mark.parametrize("url,source_type,account", [
    ("https://birchlabs.applicantpro.com/jobs/4100001", "applicantpro", "birchlabs.applicantpro.com"),
    ("https://birchlabs.isolvedhire.com/jobs/", "applicantpro", "birchlabs.isolvedhire.com"),
    ("https://birchlabs.careerplug.com/jobs/3600001", "careerplug", "birchlabs"),
    ("https://birchlabs.hire.trakstar.com/jobs/fk0abcd/", "trakstar", "birchlabs"),
    ("https://birchlabs.applicantstack.com/x/detail/a2abcdefgh12", "applicantstack", "birchlabs"),
    ("https://birchlabs.freshteam.com/jobs/AbCdEf123456/software-engineer", "freshteam", "birchlabs"),
    ("https://app.trinethire.com/companies/40001-birch-labs/jobs/50001-engineer", "trinethire", "40001-birch-labs"),
    ("https://jobs.polymer.co/birchlabs/40001", "polymer", "birchlabs"),
])
def test_links_name_the_board(url, source_type, account):
    found = detect_source_from_url(url)
    assert found is not None and found.source_type.value == source_type and found.source_account == account
    [target] = read_targets(source_type, account)
    assert target.host == found.source_host


@pytest.mark.parametrize("url", [
    "https://www.applicantpro.com/jobs/", "https://feeds.isolvedhire.com/site_map_index.xml",
    "https://www.careerplug.com/jobs", "https://birchlabs.careerplug.com/j/abc", "https://hire.trakstar.com/",
    "https://birchlabs.applicantstack.com/x/attachment/1", "https://www.freshteam.com/jobs",
    "https://app.trinethire.com/users/sign_in", "https://jobs.polymer.co/packs/js/app.js",
    "https://jobs.polymer.co/birchlabs/apply/now",
])
def test_other_addresses_are_not_boards(url):
    found = detect_source_from_url(url)
    new = {"applicantpro", "careerplug", "trakstar", "applicantstack", "freshteam", "trinethire", "polymer"}
    assert found is None or found.source_type.value not in new


@pytest.mark.parametrize("platform,external,source_type,account", [
    ("applicantpro", "birchlabs:4100001", "applicantpro", "birchlabs.applicantpro.com"),
    ("isolvedhire", "birchlabs:4100001", "applicantpro", "birchlabs.isolvedhire.com"),
    ("careerplug", "birch-labs-careers:3600001", "careerplug", "birch-labs-careers"),
    ("trakstar", "birchlabs:fk0abcd", "trakstar", "birchlabs"),
    ("applicantstack", "birchlabs:a2abcdefgh12", "applicantstack", "birchlabs"),
    ("freshteam", "birchlabs:AbCdEf123456", "freshteam", "birchlabs"),
    ("trinethire", "40001-birch-labs:50001", "trinethire", "40001-birch-labs"),
    ("polymer", "birchlabs:40001", "polymer", "birchlabs"),
])
def test_freehire_names_the_board(platform, external, source_type, account):
    assert platform in PLATFORMS and platform not in BYPASSED
    found = board_of({"source": platform, "external_id": external, "url": ""})
    assert found is not None and found[:2] == (source_type, account)


def test_platforms_left_unread_are_named_and_never_asked_of_freehire():
    for platform in ("hiringthing", "cornerstone", "jobscore", "keka"):
        assert platform not in PLATFORMS
    assert {"jobscore.com", "csod.com", "hiringthing.com", "keka.com"} <= set(UNREAD_SITES)


@pytest.mark.parametrize("source_type,account,page_url,body,rows", [
    ("careerplug", "birchlabs", "careerplug.com/jobs",
     pages.careerplug_board(pages.careerplug_row(3600001, "Software Engineer", "Seattle, WA")), 1),
    ("trakstar", "birchlabs", "/jobfeeds/birchlabs", pages.trakstar_feed(), 2),
    ("applicantstack", "birchlabs", "/x/openings", pages.applicantstack_board(), 2),
    ("freshteam", "birchlabs", "freshteam.com/jobs", pages.freshteam_board(), 2),
    ("trinethire", "40001-birch-labs", "/jobs", pages.trinethire_board(), 2),
    ("polymer", "birchlabs", "polymer.co/birchlabs", pages.polymer_board(), 2),
])
def test_add_routes_and_name_search_read_the_board(source_type, account, page_url, body, rows):
    assert len(board_jobs(BoardRef(source_type, account), fetch_text=lambda url, **kwargs: body)) == rows
    link = {"careerplug": "https://birchlabs.careerplug.com/jobs", "trakstar": "https://birchlabs.hire.trakstar.com/",
            "applicantstack": "https://birchlabs.applicantstack.com/x/openings",
            "freshteam": "https://birchlabs.freshteam.com/jobs",
            "trinethire": "https://app.trinethire.com/companies/40001-birch-labs/jobs",
            "polymer": "https://jobs.polymer.co/birchlabs"}[source_type]
    ref = careers_page_token(f'<a href="{link}">Jobs</a>')
    assert ref is not None and ref.source_type == source_type and ref.token == account


def test_applicantpro_sample_read_asks_the_page_then_its_list():
    def text(url, **kwargs):
        return pages.applicantpro_list() if "/core/jobs/7001" in url else pages.applicantpro_board()

    rows = board_jobs(BoardRef("applicantpro", "birchlabs.applicantpro.com"), fetch_text=text)
    assert [row["title"] for row in rows] == ["Software Engineer, New Grad", "Office Coordinator"]


@pytest.mark.parametrize("source_type,account,body", [
    ("applicantpro", "birchlabs.applicantpro.com", pages.applicantpro_board("Birch Labs")),
    ("careerplug", "birchlabs", pages.careerplug_board("", name="Birch Labs")),
    ("trakstar", "birchlabs", pages.trakstar_feed("Birch Labs")),
    ("applicantstack", "birchlabs", pages.applicantstack_board("Birch Labs")),
    ("trinethire", "40001-birch-labs", pages.trinethire_board("Birch Labs")),
    ("polymer", "birchlabs", pages.polymer_board("Birch Labs")),
])
def test_the_board_names_its_company(source_type, account, body):
    found = read_board_evidence(source_type, account, fetch_text=lambda url, **kwargs: body)
    assert found.owner == "Birch Labs" and not found.unavailable


def test_the_scheduler_reads_every_new_platform():
    supported = build_default_source_dispatcher().supported_source_types
    assert {SourceType.APPLICANTPRO, SourceType.CAREERPLUG, SourceType.TRAKSTAR, SourceType.APPLICANTSTACK,
            SourceType.FRESHTEAM, SourceType.TRINETHIRE, SourceType.POLYMER} <= supported
