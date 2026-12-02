"""ClearCompany boards (DIS-09, Chat 9). Every company, posting and board here is fictional."""

from __future__ import annotations

import httpx
import pytest

from backend.app.adapters import clearcompany
from backend.app.coverage.host_policy import read_targets
from backend.app.coverage.identity import read_board_evidence
from backend.app.coverage.probing import BoardRef, board_jobs
from backend.app.discovery.detector import detect_source_from_url
from backend.app.discovery.freehire import board_of
from backend.app.scheduling.types import SourceType

SITE = "0b1c2d3e-4f50-4a61-8b72-93a4b5c6d7e8"

PAGE = (
    '<html><head><title>Zephyr Labs &#x2013; Careers</title>'
    '<meta property="og:title" content="Zephyr Labs &#x2013; Careers"></head><body>'
    f'<script src="https://careers-content.clearcompany.com/js/v1/career-site.js?hosted=true" data-site-id="{SITE}" '
    'data-default-source="CJB-7"></script></body></html>'
)

ROWS = [
    {"id": "aaaaaaaa-1111-2222-3333-444444444444", "positionTitle": "Software Engineer I", "userDefinedId": "1817",
     "description": "<p><strong>Software Engineer I</strong><br>Full-time</p><p>A bachelor degree in computer science.</p>",
     "location": "Huntsville AL", "locations": [{"city": "Huntsville", "subdivision": "AL", "country": "US",
                                                 "isNationwide": False, "isStatewide": False}]},
    {"id": "bbbbbbbb-1111-2222-3333-444444444444", "positionTitle": "Data Analyst", "userDefinedId": "",
     "description": "<p>Remote across the country.</p>", "location": "",
     "locations": [{"city": "", "subdivision": "", "country": "US", "isNationwide": True, "isStatewide": False}]},
    {"id": "cccccccc-1111-2222-3333-444444444444", "positionTitle": "  ", "description": "", "locations": []},
]


def client(rows=ROWS, total=None, page_size=None, asked=None):
    def handler(request):
        if asked is not None:
            asked.append(str(request.url))
        if request.url.host == "apply.clearcompany.com" and request.url.path == "/zephyrlabs":
            return httpx.Response(200, text=PAGE)
        if request.url.host == "careers-api.clearcompany.com" and request.url.path == f"/v1/{SITE}":
            index = int(request.url.params["pageIndex"])
            size = page_size or int(request.url.params["pageSize"])
            chunk = rows[index * size:(index + 1) * size]
            return httpx.Response(200, json={"results": chunk, "currentPageIndex": index,
                                             "totalCount": len(rows) if total is None else total,
                                             "currentPageCount": len(chunk)})
        return httpx.Response(404, text="")

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_a_board_is_read_whole_in_one_list_with_each_description():
    asked = []
    jobs = clearcompany.fetch_clearcompany_jobs(source_account="ZephyrLabs", company_name="Zephyr Labs",
                                                client=client(asked=asked))

    assert [job.title for job in jobs] == ["Software Engineer I", "Data Analyst"]
    first, second = jobs
    assert first.source == "clearcompany" and first.external_id == ROWS[0]["id"] and first.requisition_id == "1817"
    assert first.location == "Huntsville, AL, US"
    assert "bachelor degree in computer science" in first.description and "<p>" not in first.description
    assert first.official_url == f"https://apply.clearcompany.com/zephyrlabs?jobId={ROWS[0]['id']}"
    assert second.location == "United States" and second.requisition_id == ROWS[1]["id"]
    # The board page, then one list request with the board's own source code; nothing per posting.
    assert len(asked) == 2 and "source=CJB-7" in asked[1] and "pageSize=500" in asked[1]


def test_a_larger_board_is_paged_until_it_adds_up():
    rows = [dict(ROWS[0], id=f"{n:08d}-1111-2222-3333-444444444444", positionTitle=f"Engineer {n}") for n in range(7)]
    jobs = clearcompany.fetch_clearcompany_jobs(source_account="zephyrlabs", company_name="Zephyr Labs",
                                                client=client(rows=rows, page_size=3))
    assert len(jobs) == 7


def test_a_list_that_ends_short_of_its_count_closes_nothing():
    with pytest.raises(ValueError, match="ended at 3 of 9"):
        clearcompany.fetch_clearcompany_jobs(source_account="zephyrlabs", company_name="Zephyr Labs",
                                             client=client(total=9))


def test_a_page_that_names_no_career_site_is_not_a_read():
    def handler(request):
        return httpx.Response(200, text="<html><title>Moved</title></html>")

    with pytest.raises(ValueError, match="names no career site"):
        clearcompany.fetch_clearcompany_jobs(source_account="zephyrlabs", company_name="Zephyr Labs",
                                             client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("url", [
    "https://apply.clearcompany.com/zephyrlabs?jobId=aaaaaaaa-1111-2222-3333-444444444444",
    "https://apply.clearcompany.com/ZephyrLabs/",
    "https://zephyrlabs.hrmdirect.com/employment/job-opening.php?req=1817",
    "https://zephyrlabs.clearcompany.com/careers/jobs/aaaaaaaa-1111-2222-3333-444444444444/apply?source=CJB-0",
])
def test_board_links_name_the_board(url):
    ref = detect_source_from_url(url)
    assert ref is not None and ref.source_type == SourceType.CLEARCOMPANY
    assert ref.source_account == "zephyrlabs" and ref.source_host == "apply.clearcompany.com"


@pytest.mark.parametrize("url", [
    "https://apply.clearcompany.com/",
    "https://apply.clearcompany.com/internal/x",
    "https://www.clearcompany.com/careers/",
    "https://careers-api.clearcompany.com/v1/x",
    "https://zephyrlabs.clearcompany.com/blog/post",
    "https://www.hrmdirect.com/",
])
def test_other_clearcompany_addresses_are_not_boards(url):
    ref = detect_source_from_url(url)
    assert ref is None or ref.source_type != SourceType.CLEARCOMPANY


def test_freehire_names_the_board():
    found = board_of({"source": "hrmdirect", "external_id": "zephyrlabs:aaaaaaaa-1111-2222-3333-444444444444",
                      "url": ""})
    assert found is not None and found[0] == "clearcompany" and found[1] == "zephyrlabs"


def test_robots_are_asked_for_the_board_page_and_the_list():
    hosts = {target.host: target.paths for target in read_targets("clearcompany", "zephyrlabs")}
    assert hosts["apply.clearcompany.com"] == ("/zephyrlabs",)
    assert "careers-api.clearcompany.com" in hosts


def test_the_board_page_names_its_company():
    found = read_board_evidence("clearcompany", "zephyrlabs", fetch_text=lambda url, **kwargs: PAGE)
    assert found.owner == "Zephyr Labs" and not found.unavailable
    missing = read_board_evidence("clearcompany", "zephyrlabs", fetch_text=lambda url, **kwargs: "<html></html>")
    assert missing.owner is None and missing.unavailable


def test_the_add_routes_sample_the_board():
    def fetch(url, **kwargs):
        return {"results": ROWS[:2], "totalCount": 2}

    rows = board_jobs(BoardRef("clearcompany", "zephyrlabs"), fetch=fetch, fetch_text=lambda url, **kwargs: PAGE)
    assert [row["title"] for row in rows] == ["Software Engineer I", "Data Analyst"]
    assert board_jobs(BoardRef("clearcompany", "zephyrlabs"), fetch=fetch,
                      fetch_text=lambda url, **kwargs: "<html></html>") == []
