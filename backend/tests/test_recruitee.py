"""Recruitee career sites (DIS-09, Chat 9). Every company, offer and site here is fictional."""

from __future__ import annotations

import httpx
import pytest

from backend.app.adapters import recruitee
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.identity import read_board_evidence
from backend.app.coverage.probing import BoardRef, board_jobs, careers_page_token
from backend.app.discovery.detector import detect_source_from_url
from backend.app.discovery.freehire import board_of
from backend.app.scheduling.types import SourceType

HOST = "zephyrlabs.recruitee.com"


def offer(number, title="Software Engineer", *, code="fulltime_permanent", remote=False, status="published",
          company="Zephyr Labs Inc."):
    return {
        "id": 900 + number, "title": title, "status": status, "company_name": company,
        "careers_url": f"https://{HOST}/o/software-engineer-{number}", "location": "Austin, Texas, United States",
        "city": "Austin", "state_name": "Texas", "country": "United States", "remote": remote,
        "employment_type_code": code, "published_at": "2026-11-24 02:36:48 UTC",
        "description": "<p>Build fictional software.</p>",
        "requirements": "<p>A bachelor's degree in computer science.</p>",
    }


def client(offers):
    def handler(request):
        if request.url.path == "/api/offers/":
            return httpx.Response(200, json={"offers": offers})
        return httpx.Response(404, text="")

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_a_site_is_read_whole_from_its_offers():
    jobs = recruitee.fetch_recruitee_jobs(source_account=HOST, company_name="Zephyr Labs",
                                          client=client([offer(1), offer(2, "Data Analyst", code="internship",
                                                                         remote=True), offer(3, status="draft")]))
    assert jobs.complete and [job.external_id for job in jobs] == ["901", "902"]
    first, second = jobs
    assert first.employment_type == "full-time" and second.employment_type == "internship"
    assert first.location == "Austin, Texas, United States" and second.location.endswith("(Remote)")
    assert "bachelor's degree in computer science" in first.description and "Build fictional software" in first.description
    assert first.posted_at is not None and first.posted_at.isoformat() == "2026-11-24T02:36:48+00:00"
    assert first.hiring_organizations == ("Zephyr Labs Inc.",)


@pytest.mark.parametrize("code,kind", [("fulltime", "full-time"), ("fulltime_fixed_term", "full-time"),
                                       ("parttime_permanent", "part-time"), ("contract", "contract"),
                                       ("freelance", "contract"), ("traineeship", "internship"), ("", None)])
def test_employment_types(code, kind):
    assert recruitee.employment_type(code) == kind


def test_an_answer_that_is_not_a_list_is_not_a_read():
    def handler(request):
        return httpx.Response(200, json={"error": "not found"})

    with pytest.raises(ValueError, match="not a Recruitee offers list"):
        recruitee.fetch_recruitee_jobs(source_account=HOST, company_name="Zephyr Labs",
                                       client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("url", [f"https://{HOST}/o/software-engineer-1", f"https://{HOST}/", f"https://{HOST}/api/offers/"])
def test_recruitee_links_name_the_site(url):
    ref = detect_source_from_url(url)
    assert ref is not None and ref.source_type == SourceType.RECRUITEE and ref.source_account == HOST


@pytest.mark.parametrize("url", ["https://www.recruitee.com/", "https://docs.recruitee.com/docs/feed", f"https://{HOST}/v/x"])
def test_other_addresses_are_not_boards(url):
    ref = detect_source_from_url(url)
    assert ref is None or ref.source_type != SourceType.RECRUITEE


def test_freehire_names_the_site():
    found = board_of({"source": "recruitee", "external_id": "zephyrlabs:2843856", "url": ""})
    assert found is not None and found[:2] == ("recruitee", HOST)


def test_robots_are_asked_for_the_offers():
    [target] = read_targets("recruitee", HOST)
    assert target.host == HOST and "/api/offers/" in target.paths


def test_the_offers_name_the_company_and_name_search_reads_a_linked_site():
    body = {"offers": [offer(1), offer(2)]}
    found = read_board_evidence("recruitee", HOST, fetch=lambda url, **kwargs: body)
    assert found.owner == "Zephyr Labs Inc." and not found.unavailable
    rows = board_jobs(BoardRef("recruitee", HOST), fetch=lambda url, **kwargs: body)
    assert [row["title"] for row in rows] == ["Software Engineer", "Software Engineer"]
    ref = careers_page_token(f'<a href="https://{HOST}/o/software-engineer-1">Jobs</a>')
    assert ref is not None and ref.source_type == "recruitee" and ref.token == HOST
