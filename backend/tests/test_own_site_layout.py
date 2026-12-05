"""An employer's own careers site read through the sitemaps its robots.txt names (Chat 10, 2026-12-04; DIS-19).

Shapes taken from real sites (a title, then "job" and an id; a language, "jobs", an id and a title; an id token
inside a title's numbers); hosts and postings are fictional.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.app.adapters.sitemap_jobs import fetch_sitemap_jobs, own_site_matcher
from backend.tests.test_sitemap_jobs_adapter import MemoryStore, posting_page, site, sitemap

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)
HOST = "careers.example-insurer.test"


def robots(*sitemaps: str, disallow: str = "") -> str:
    lines = ["User-agent: *", f"Disallow: {disallow}"] + [f"Sitemap: {url}" for url in sitemaps]
    return "\n".join(lines)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"https://{HOST}/software-engineer-ii/job/R-12345", ("R-12345", "software-engineer-ii", 0)),
        (f"https://{HOST}/de/software-entwickler/job/R-12345", ("R-12345", "software-entwickler", 1)),
        (f"https://{HOST}/en/jobs/j00012345/data-engineer/", ("j00012345", "data-engineer", 0)),
        (f"http://{HOST}/job/data-engineer-ii/columbus-oh/R-555/", ("R-555", "data-engineer-ii", 0)),
        (f"https://{HOST}/job/6950673/store-support-starting-at-15-00-an-hour-dayton-oh/",
         ("6950673", "store-support-starting-at-15-00-an-hour-dayton-oh", 0)),
        (f"https://{HOST}/job/platform-engineer-api-2139/", ("2139", "platform-engineer-api", 0)),
        (f"https://{HOST}/jobs/job/100838-account-executive/", ("100838", "account-executive", 0)),
    ],
)
def test_a_posting_address_is_read_from_its_shape(url, expected) -> None:
    found = own_site_matcher(HOST)(url)
    assert (found["id"], found["slug"], found["rank"]) == expected


@pytest.mark.parametrize(
    "url",
    [
        f"https://{HOST}/jobs",
        f"https://{HOST}/en/jobs/search?q=engineer",
        f"https://{HOST}/about-us/our-teams",
        f"https://other.example-insurer.test/software-engineer/job/R-1",
    ],
)
def test_pages_that_are_not_postings_are_left_out(url) -> None:
    assert own_site_matcher(HOST)(url) is None


def test_an_own_site_is_read_through_the_sitemap_robots_names_and_keeps_robots_rules() -> None:
    swe = f"https://{HOST}/software-engineer-ii/job/R-100"
    swe_de = f"https://{HOST}/de/softwareentwickler-ii/job/R-100"
    hidden = f"https://{HOST}/private/software-engineer/job/R-200"
    clerk = f"https://{HOST}/claims-clerk/job/R-300"
    named = f"https://{HOST}/jobs-sitemap.xml"
    client, asked = site({
        f"https://{HOST}/sitemap.xml": sitemap(f"https://{HOST}/about-us"),
        f"https://{HOST}/robots.txt": robots(named, "https://elsewhere.test/sitemap.xml", disallow="/private/"),
        named: sitemap(swe_de, swe, hidden, clerk),
        swe: posting_page("Software Engineer II"),
    })

    jobs = list(fetch_sitemap_jobs(host=HOST, company_name="Example Insurer", client=client,
                                   should_fetch_detail=lambda title: "Clerk" not in title, store=MemoryStore(),
                                   now=lambda: NOW, pause_seconds=0))

    by_id = {job.external_id: job for job in jobs}
    # The English page is read, once; the clerk is kept from its title alone; robots keeps /private/ out.
    assert set(by_id) == {"R-100", "R-300"}
    assert by_id["R-100"].official_url == swe and "Build tax software" in by_id["R-100"].description
    assert by_id["R-300"].description == ""
    assert swe_de not in asked and hidden not in asked and "https://elsewhere.test/sitemap.xml" not in asked


def test_a_radancy_site_is_still_read_as_radancy() -> None:
    radancy = f"https://{HOST}/job/columbus/software-engineer/27595/101"
    client, asked = site({
        f"https://{HOST}/sitemap.xml": sitemap(radancy),
        radancy: posting_page("Software Engineer"),
    })

    jobs = list(fetch_sitemap_jobs(host=HOST, company_name="Example Insurer", client=client,
                                   should_fetch_detail=lambda _title: True, store=MemoryStore(),
                                   now=lambda: NOW, pause_seconds=0))

    assert [job.external_id for job in jobs] == ["101"]
    assert f"https://{HOST}/robots.txt" not in asked


def test_an_own_site_with_no_posting_fails_and_closes_nothing() -> None:
    client, _asked = site({
        f"https://{HOST}/sitemap.xml": sitemap(f"https://{HOST}/about-us"),
        f"https://{HOST}/robots.txt": robots(),
    })

    with pytest.raises(ValueError):
        fetch_sitemap_jobs(host=HOST, company_name="Example Insurer", client=client, store=MemoryStore(),
                           now=lambda: NOW, pause_seconds=0)
