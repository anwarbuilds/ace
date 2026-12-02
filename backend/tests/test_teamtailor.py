"""Teamtailor career sites (DIS-09, Chat 9). Every company, opening and site here is fictional."""

from __future__ import annotations

import httpx
import pytest

from backend.app.adapters import teamtailor
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.identity import read_board_evidence
from backend.app.coverage.probing import BoardRef, board_jobs
from backend.app.discovery.detector import detect_source_from_url
from backend.app.discovery.freehire import BYPASSED, PLATFORMS
from backend.app.scheduling.types import SourceType


def item(number: int, title: str = "Software Engineer, New Grad", *, city="Austin", country="United States",
         remote="none") -> str:
    return (
        f"<item><title>{title}</title>"
        f"<description>&lt;p&gt;Build fictional software. A bachelor&amp;#39;s degree in computer science.&lt;/p&gt;"
        f"</description><pubDate>Wed, 25 Nov 2026 16:33:05 +0100</pubDate>"
        f"<link>https://zephyrlabs.teamtailor.com/jobs/{8000000 + number}-software-engineer</link>"
        f"<remoteStatus>{remote}</remoteStatus><guid>guid-{number}</guid>"
        f"<tt:locations><tt:location><tt:name>{city}</tt:name><tt:city>{city}</tt:city>"
        f"<tt:country>{country}</tt:country></tt:location></tt:locations>"
        f"<tt:department>Engineering</tt:department></item>"
    )


def feed(items: str, name: str = "Zephyr Labs") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:tt="https://teamtailor.com/locations">'
        f"<channel><title>{name}</title><description>Current job openings</description>"
        f"<link>https://zephyrlabs.teamtailor.com/jobs</link>{items}</channel></rss>"
    )


def client(body: str, asked=None):
    def handler(request):
        if asked is not None:
            asked.append(str(request.url))
        if request.url.path == "/jobs.rss":
            return httpx.Response(200, text=body, headers={"Content-Type": "application/rss+xml"})
        return httpx.Response(404, text="")

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_a_site_is_read_whole_from_its_feed():
    asked = []
    jobs = teamtailor.fetch_teamtailor_jobs(source_account="zephyrlabs.teamtailor.com", company_name="Zephyr Labs",
                                            client=client(feed(item(1) + item(2, "Office Manager", remote="fully")),
                                                          asked))
    assert asked == ["https://zephyrlabs.teamtailor.com/jobs.rss"]
    assert jobs.complete and [job.external_id for job in jobs] == ["8000001", "8000002"]
    first, second = jobs
    assert first.source == "teamtailor" and first.location == "Austin, United States"
    assert first.official_url == "https://zephyrlabs.teamtailor.com/jobs/8000001-software-engineer"
    assert "bachelor's degree in computer science" in first.description and "<p>" not in first.description
    assert first.posted_at is not None and first.posted_at.isoformat() == "2026-11-25T16:33:05+01:00"
    assert second.location == "Austin, United States (Remote)"


def test_a_feed_of_a_hundred_openings_or_more_closes_nothing():
    jobs = teamtailor.fetch_teamtailor_jobs(source_account="zephyrlabs.teamtailor.com", company_name="Zephyr Labs",
                                            client=client(feed("".join(item(n) for n in range(100)))))
    assert len(jobs) == 100 and jobs.complete is False


def test_an_answer_that_is_not_a_feed_is_not_a_read():
    with pytest.raises(ValueError, match="not a Teamtailor job feed"):
        teamtailor.fetch_teamtailor_jobs(source_account="zephyrlabs.teamtailor.com", company_name="Zephyr Labs",
                                         client=client("<html><title>We moved</title></html>"))


def test_a_company_domain_is_a_site_too():
    jobs = teamtailor.fetch_teamtailor_jobs(source_account="https://careers.zephyrlabs.example/",
                                            company_name="Zephyr Labs", client=client(feed(item(3))))
    assert len(jobs) == 1


@pytest.mark.parametrize("url", [
    "https://zephyrlabs.teamtailor.com/jobs/8000001-software-engineer",
    "https://zephyrlabs.teamtailor.com/jobs",
    "https://zephyrlabs.teamtailor.com/",
])
def test_teamtailor_links_name_the_site(url):
    ref = detect_source_from_url(url)
    assert ref is not None and ref.source_type == SourceType.TEAMTAILOR
    assert ref.source_account == "zephyrlabs.teamtailor.com"


@pytest.mark.parametrize("url", [
    "https://www.teamtailor.com/en/careers",
    "https://app.teamtailor.com/companies/x",
    "https://zephyrlabs.teamtailor.com/app/login",
])
def test_teamtailor_pages_that_are_not_career_sites_are_not_boards(url):
    ref = detect_source_from_url(url)
    assert ref is None or ref.source_type != SourceType.TEAMTAILOR


def test_freehire_is_never_asked_for_teamtailor():
    assert "teamtailor" in BYPASSED and "teamtailor" not in PLATFORMS


def test_robots_are_asked_for_the_feed():
    [target] = read_targets("teamtailor", "zephyrlabs.teamtailor.com")
    assert target.host == "zephyrlabs.teamtailor.com" and "/jobs.rss" in target.paths
    assert read_targets("teamtailor", "not a host") == ()


def test_the_feed_names_its_company():
    found = read_board_evidence("teamtailor", "zephyrlabs.teamtailor.com",
                                fetch_text=lambda url, **kwargs: feed(item(1)))
    assert found.owner == "Zephyr Labs" and not found.unavailable
    broken = read_board_evidence("teamtailor", "zephyrlabs.teamtailor.com", fetch_text=lambda url, **kwargs: "")
    assert broken.owner is None and broken.unavailable


def test_the_add_routes_sample_the_site():
    rows = board_jobs(BoardRef("teamtailor", "zephyrlabs.teamtailor.com"),
                      fetch_text=lambda url, **kwargs: feed(item(1) + item(2)))
    assert [row["id"] for row in rows] == ["8000001", "8000002"]
