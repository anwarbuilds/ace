"""Pinpoint career sites (DIS-09, Chat 9). Every company, posting and site here is fictional."""

from __future__ import annotations

import httpx
import pytest

from backend.app.adapters import pinpoint
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.identity import read_board_evidence
from backend.app.coverage.probing import BoardRef, board_jobs, careers_page_token, ref_belongs_to
from backend.app.discovery.detector import detect_source_from_url
from backend.app.discovery.freehire import board_of
from backend.app.scheduling.types import SourceType

HOST = "zephyrlabs.pinpointhq.com"


def row(number, title="Software Engineer I", *, employment="full_time", workplace="onsite"):
    return {
        "id": str(5000 + number), "title": title, "url": f"https://{HOST}/en/postings/aaaa-{number}",
        "path": f"/en/postings/aaaa-{number}", "employment_type": employment, "workplace_type": workplace,
        "description": "<p>Build fictional software.</p>", "key_responsibilities_header": "Key Responsibilities",
        "key_responsibilities": "<ul><li>Write code</li></ul>",
        "skills_knowledge_expertise_header": "Skills, Knowledge & Expertise",
        "skills_knowledge_expertise": "<p>A bachelor's degree in computer science.</p>",
        "benefits_header": "Benefits", "benefits": "<p>Fictional benefits.</p>",
        "location": {"id": "1", "city": "Arlington", "name": "Arlington, VA", "province": "Virginia"},
        "job": {"id": "9", "requisition_id": f"PIN-{number:04d}", "department": {"name": "Engineering"}},
        "compensation": "$90,000 - $120,000 / year",
    }


PAGE = ('<html><head><title>Jobs at Zephyr Labs | Zephyr Labs Careers</title>'
        '<meta property="og:title" content="Careers at Zephyr Labs"></head></html>')


def client(rows, asked=None):
    def handler(request):
        if asked is not None:
            asked.append(str(request.url))
        if request.url.path == "/postings.json":
            return httpx.Response(200, json={"data": rows})
        return httpx.Response(404, text="")

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_a_site_is_read_whole_from_its_list():
    asked = []
    jobs = pinpoint.fetch_pinpoint_jobs(source_account=HOST, company_name="Zephyr Labs",
                                        client=client([row(1), row(2, "Office Manager", workplace="remote",
                                                                   employment="part_time")], asked))
    assert asked == [f"https://{HOST}/postings.json"]
    assert jobs.complete and [job.external_id for job in jobs] == ["5001", "5002"]
    first, second = jobs
    assert first.requisition_id == "PIN-0001" and first.employment_type == "full-time"
    assert first.location == "Arlington, VA" and first.official_url == f"https://{HOST}/en/postings/aaaa-1"
    for words in ("Build fictional software", "Write code", "bachelor's degree in computer science"):
        assert words in first.description
    assert "<p>" not in first.description
    assert second.location == "Arlington, VA (Remote)" and second.employment_type == "part-time"


def test_a_large_list_is_whole_but_a_huge_one_closes_nothing():
    big = pinpoint.fetch_pinpoint_jobs(source_account=HOST, company_name="Zephyr Labs",
                                       client=client([row(n) for n in range(218)]))
    assert len(big) == 218 and big.complete is True
    huge = pinpoint.fetch_pinpoint_jobs(source_account=HOST, company_name="Zephyr Labs",
                                        client=client([row(n) for n in range(1000)]))
    assert huge.complete is False


def test_a_city_alone_gets_its_state():
    place = dict(row(3), location={"id": "2", "city": "Mojave", "name": "Mojave", "province": "California"})
    [job] = pinpoint.fetch_pinpoint_jobs(source_account=HOST, company_name="Zephyr Labs", client=client([place]))
    assert job.location == "Mojave, California"


def test_an_answer_that_is_not_a_list_is_not_a_read():
    def handler(request):
        return httpx.Response(200, text="<html>moved</html>")

    with pytest.raises(ValueError, match="not a Pinpoint postings list"):
        pinpoint.fetch_pinpoint_jobs(source_account=HOST, company_name="Zephyr Labs",
                                     client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("url", [f"https://{HOST}/en/postings/aaaa-1", f"https://{HOST}/", f"https://{HOST}/postings.json"])
def test_pinpoint_links_name_the_site(url):
    ref = detect_source_from_url(url)
    assert ref is not None and ref.source_type == SourceType.PINPOINT and ref.source_account == HOST


@pytest.mark.parametrize("url", ["https://www.pinpointhq.com/legal", f"https://{HOST}/mydata/x", "https://app.pinpointhq.com/x"])
def test_other_pinpoint_pages_are_not_boards(url):
    ref = detect_source_from_url(url)
    assert ref is None or ref.source_type != SourceType.PINPOINT


def test_freehire_names_the_site():
    found = board_of({"source": "pinpoint", "external_id": "zephyrlabs:629297", "url": ""})
    assert found is not None and found[0] == "pinpoint" and found[1] == HOST


def test_robots_are_asked_for_the_list():
    [target] = read_targets("pinpoint", HOST)
    assert target.host == HOST and "/postings.json" in target.paths


def test_the_site_names_its_company():
    found = read_board_evidence("pinpoint", HOST, fetch_text=lambda url, **kwargs: PAGE)
    assert found.owner == "Zephyr Labs" and not found.unavailable
    assert pinpoint.site_name("<title>Jobs at Zephyr Labs | Zephyr Labs Careers</title>") == "Zephyr Labs"


def test_name_search_reads_a_newer_reader_linked_from_the_company_page():
    """A careers page that links its Pinpoint site is read and accepted only when the site names the company."""

    careers = f'<html><a href="https://{HOST}/en/postings/aaaa-1">Open roles</a></html>'
    ref = careers_page_token(careers)
    assert ref is not None and ref.source_type == "pinpoint" and ref.token == HOST
    rows = board_jobs(ref, fetch=lambda url, **kwargs: {"data": [row(1)]}, fetch_text=lambda url, **kwargs: PAGE)
    assert [item["title"] for item in rows] == ["Software Engineer I"]
    assert ref_belongs_to(company="Zephyr Labs", ref=ref, jobs=rows, fetch=lambda url, **kwargs: None,
                          fetch_text=lambda url, **kwargs: PAGE)
    other = PAGE.replace("Zephyr Labs", "Cedar Works")
    assert ref_belongs_to(company="Zephyr Labs", ref=ref, jobs=rows, fetch=lambda url, **kwargs: None,
                          fetch_text=lambda url, **kwargs: other) is None
    assert ref_belongs_to(company="Zephyr Labs", ref=ref, jobs=rows, fetch=lambda url, **kwargs: None,
                          fetch_text=lambda url, **kwargs: "<html></html>") is None
