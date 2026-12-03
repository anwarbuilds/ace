"""JazzHR boards (DIS-09, Chat 9). Every company, posting and board here is fictional."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from backend.app.adapters import jazzhr
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.identity import read_board_evidence
from backend.app.coverage.probing import BoardRef, board_jobs, careers_page_token
from backend.app.discovery.detector import detect_source_from_url
from backend.app.discovery.freehire import board_of
from backend.app.scheduling.types import SourceType

NOW = datetime(2026, 12, 3, 2, 0, tzinfo=timezone.utc)


def item(code, title, place):
    return (
        "<li class=\"list-group-item\"><h3 class='list-group-item-heading'>"
        f'<a href="https://zephyrlabs.applytojob.com/apply/{code}/{title.replace(" ", "-")}">\n   {title}   </a></h3>'
        "<ul class='list-inline list-group-item-text'>"
        f"<li><i class='fa fa-map-marker'></i>{place}</li></ul></li>"
    )


BOARD = ("<html><head><title>Zephyr Labs - Career Page</title></head><body><ul class='list-group'>"
         + item("aB3dE5fG7h", "Software Engineer", "Austin, TX")
         + item("Zz9Yy8Xx7W", "Office Coordinator", "Remote")
         + "</ul><script src='https://app.jazz.co/widgets/resumator.js'></script></body></html>")

POSTING = ('<script type="application/ld+json">{"@context": "http://schema.org", "@type": "JobPosting", '
           '"title": "Software Engineer", "description": "<p>Build fictional software. A bachelor&#39;s degree '
           'in computer science.</p>", "datePosted": "2026-12-01", "employmentType": "FULL_TIME", '
           '"hiringOrganization": {"@type": "Organization", "name": "Zephyr Labs"}}</script>')


class MemoryStore:
    def __init__(self):
        self.rows = {}

    def load(self, urls):
        return {url: self.rows[url] for url in urls if url in self.rows}

    def save(self, readings, *, moment):
        self.rows.update({url: (reading, moment) for url, reading in readings.items()})


def client(asked):
    def handler(request):
        asked.append(request.url.path)
        if request.url.path == "/apply":
            return httpx.Response(200, text=BOARD)
        if request.url.path.startswith("/apply/aB3dE5fG7h"):
            return httpx.Response(200, text=POSTING)
        return httpx.Response(404, text="")

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_a_board_is_listed_and_promising_postings_are_read_whole():
    asked = []
    jobs = jazzhr.fetch_jazzhr_jobs(source_account="ZephyrLabs", company_name="Zephyr Labs", client=client(asked),
                                    should_fetch_detail=lambda title: "Engineer" in title, store=MemoryStore(),
                                    now=lambda: NOW)
    assert [job.external_id for job in jobs] == ["aB3dE5fG7h", "Zz9Yy8Xx7W"]
    first, second = jobs
    assert first.source == "jazzhr" and first.title == "Software Engineer" and first.location == "Austin, TX"
    assert first.official_url == "https://zephyrlabs.applytojob.com/apply/aB3dE5fG7h/Software-Engineer"
    assert "bachelor's degree in computer science" in first.description
    assert second.location == "Remote" and second.description == ""
    # The board, then only the posting whose title could pass.
    assert asked == ["/apply", "/apply/aB3dE5fG7h/Software-Engineer"]


def test_a_page_that_is_not_a_board_is_not_a_read():
    with pytest.raises(ValueError, match="not a JazzHR board"):
        jazzhr.listed("zephyrlabs", "<html><title>Moved</title></html>")


@pytest.mark.parametrize("url", ["https://zephyrlabs.applytojob.com/apply/aB3dE5fG7h/Software-Engineer",
                                 "https://zephyrlabs.applytojob.com/apply", "https://zephyrlabs.applytojob.com/"])
def test_jazzhr_links_name_the_board(url):
    ref = detect_source_from_url(url)
    assert ref is not None and ref.source_type == SourceType.JAZZHR and ref.source_account == "zephyrlabs"


@pytest.mark.parametrize("url", ["https://www.applytojob.com/", "https://zephyrlabs.applytojob.com/cb/x",
                                 "https://app.applytojob.com/apply"])
def test_other_addresses_are_not_boards(url):
    ref = detect_source_from_url(url)
    assert ref is None or ref.source_type != SourceType.JAZZHR


def test_freehire_names_the_board():
    found = board_of({"source": "jazzhr", "external_id": "zephyrlabs:aB3dE5fG7h", "url": ""})
    assert found is not None and found[:2] == ("jazzhr", "zephyrlabs")


def test_robots_are_asked_for_the_board_and_its_postings():
    [target] = read_targets("jazzhr", "zephyrlabs")
    assert target.host == "zephyrlabs.applytojob.com" and "/apply" in target.paths


def test_the_board_page_names_its_company():
    found = read_board_evidence("jazzhr", "zephyrlabs", fetch_text=lambda url, **kwargs: BOARD)
    assert found.owner == "Zephyr Labs" and not found.unavailable
    assert jazzhr.employer_of(POSTING) == "Zephyr Labs"


def test_add_routes_and_name_search_read_the_board():
    rows = board_jobs(BoardRef("jazzhr", "zephyrlabs"), fetch_text=lambda url, **kwargs: BOARD)
    assert [row["title"] for row in rows] == ["Software Engineer", "Office Coordinator"]
    ref = careers_page_token('<a href="https://zephyrlabs.applytojob.com/apply">Jobs</a>')
    assert ref is not None and ref.source_type == "jazzhr" and ref.token == "zephyrlabs"
