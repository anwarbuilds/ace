"""DIS-19: the lead check reads an employer's own careers site (owner approved 2026-12-06).

When a company's own website names it and links no hiring platform ACE knows, ACE tries the careers site's job
sitemap, where robots allows, and checks that the job pages name the same employer. Otherwise the lead says why.
Every company, host and posting here is fictional.
"""

from __future__ import annotations

import json

from backend.app.coverage.diagnosis import NO_BOARD_FOUND, REACHED, diagnose
from backend.app.coverage.probing import own_careers_hosts

HOME = "https://birchlabs.com"
CAREERS = "careers.birchlabs.com"
POSTING = f"https://{CAREERS}/software-engineer-new-grad/job/R-1001"


def posting_page(employer: str | None = "Birch Labs") -> str:
    data = {"@context": "https://schema.org", "@type": "JobPosting", "title": "Software Engineer, New Grad",
            "description": "<p>Build fictional software.</p>"}
    if employer:
        data["hiringOrganization"] = {"@type": "Organization", "name": employer}
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def site(*, robots: str | None = None, employer: str | None = "Birch Labs", sitemap: bool = True):
    robots = robots if robots is not None else f"User-agent: *\nDisallow: /search\nSitemap: https://{CAREERS}/jobs-sitemap.xml"
    pages = {
        f"{HOME}": '<title>Birch Labs | Fictional software</title><a href="https://careers.birchlabs.com/">Careers</a>',
        f"https://{CAREERS}/robots.txt": robots,
        f"https://{CAREERS}/jobs-sitemap.xml": (f"<urlset><url><loc>{POSTING}</loc></url></urlset>" if sitemap else ""),
        POSTING: posting_page(employer),
    }
    asked: list[str] = []

    def fetch_text(url: str, **_kwargs) -> str:
        asked.append(url)
        return pages.get(url.rstrip("/") if url.rstrip("/") == HOME else url, "")

    return fetch_text, asked


def test_careers_subdomains_on_the_same_domain_come_first():
    page = ('<a href="https://careers.birchlabs.com/en">Careers</a><a href="https://jobs.birchlabs.com/">Jobs</a>'
            '<a href="https://careers.cedarworks.com/">Not theirs</a><a href="https://careers.birchlabs.com.evil.test/">x</a>')
    assert own_careers_hosts("www.birchlabs.com", [page]) == ["careers.birchlabs.com", "jobs.birchlabs.com",
                                                              "www.birchlabs.com"]


def test_an_own_careers_site_that_names_the_employer_is_found():
    fetch_text, asked = site()
    found = diagnose("Birch Labs", fetch=lambda url, **kwargs: None, fetch_text=fetch_text,
                     refuses=lambda url: False, hosts=("birchlabs.com",))
    assert found.outcome == REACHED, found.detail
    candidate = found.candidate
    assert (candidate.source_type, candidate.source_account, candidate.source_host) == (
        "jobposting_sitemap", CAREERS, CAREERS)
    assert "lists 1 job pages that name Birch Labs" in found.detail
    # Robots first, then the sitemap it names, then one posting.
    assert f"https://{CAREERS}/jobs-sitemap.xml" in asked and POSTING in asked


def test_job_pages_naming_someone_else_are_not_taken():
    fetch_text, _asked = site(employer="Cedar Works")
    found = diagnose("Birch Labs", fetch=lambda url, **kwargs: None, fetch_text=fetch_text,
                     refuses=lambda url: False, hosts=("birchlabs.com",))
    assert found.outcome == NO_BOARD_FOUND and found.candidate is None
    assert "name Cedar Works, not Birch Labs" in found.detail


def test_job_pages_without_job_data_are_named_as_the_reason():
    fetch_text, _asked = site(employer=None)
    found = diagnose("Birch Labs", fetch=lambda url, **kwargs: None, fetch_text=fetch_text,
                     refuses=lambda url: False, hosts=("birchlabs.com",))
    assert found.outcome == NO_BOARD_FOUND
    assert "carry no job data naming an employer" in found.detail


def test_robots_that_refuse_the_sitemap_are_respected():
    fetch_text, asked = site(robots="User-agent: *\nDisallow: /")
    found = diagnose("Birch Labs", fetch=lambda url, **kwargs: None, fetch_text=fetch_text,
                     refuses=lambda url: False, hosts=("birchlabs.com",))
    assert found.outcome == NO_BOARD_FOUND
    assert f"{CAREERS} does not allow ACE to read its sitemap" in found.detail
    assert f"https://{CAREERS}/jobs-sitemap.xml" not in asked and POSTING not in asked


def test_a_site_with_no_job_sitemap_says_so():
    fetch_text, _asked = site(sitemap=False, robots="User-agent: *\nDisallow:")
    found = diagnose("Birch Labs", fetch=lambda url, **kwargs: None, fetch_text=fetch_text,
                     refuses=lambda url: False, hosts=("birchlabs.com",))
    assert found.outcome == NO_BOARD_FOUND
    assert "lists no job pages in a sitemap" in found.detail
