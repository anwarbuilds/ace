"""Fictional pages for the Chat 10 readers (DIS-09 part 3). Every company, posting and board here is fictional.

Each builder makes the page a platform answers, in the shape ACE reads: the
board page or feed, and one posting page.
"""

from __future__ import annotations

import json


def jobposting(title: str, employer: str, text: str = "Build fictional software. A bachelor's degree in computer science.") -> str:
    return ('<script type="application/ld+json">' + json.dumps({
        "@context": "https://schema.org", "@type": "JobPosting", "title": title, "description": f"<p>{text}</p>",
        "datePosted": "2026-12-01", "employmentType": "FULL_TIME",
        "hiringOrganization": {"@type": "Organization", "name": employer},
    }) + "</script>")


# ApplicantPro and iSolvedHire: the board page holds the site number and list settings; the list is JSON.
def applicantpro_board(name: str = "Birch Labs") -> str:
    return (f"<html><head><title>Job Listings - {name} Jobs</title></head><body><script>"
            f'mountingData.courierCurrentRouteData = {{"domain_id":"7001","career_site_name":"{name}"}};'
            "window.bootstrapVue('#job_listings', [ 'JobListings' ], { componentData: { organizationId : 9001, "
            'domainId : 7001, getParams : {"cityUrl":"","isInternal":0,"showLocation":1}, '
            'domainName : "applicantpro.com", subdomainName : "birchlabs" }});</script></body></html>')


def applicantpro_list(host: str = "birchlabs.applicantpro.com", jobs=None) -> str:
    jobs = jobs if jobs is not None else [
        {"id": 4100001, "title": "Software Engineer, New Grad", "city": "Seattle", "abbreviation": "WA", "iso3": "USA",
         "employmentType": "Full Time", "jobUrl": f"https://{host}/jobs/4100001"},
        {"id": 4100002, "title": "Office Coordinator", "city": "Boise", "abbreviation": "ID", "iso3": "USA",
         "employmentType": "Part Time", "jobUrl": f"https://{host}/jobs/4100002"},
    ]
    return json.dumps({"success": True, "message": "", "data": {"jobs": jobs, "jobCount": len(jobs)}})


# CareerPlug: thirty postings a page, each an <a aria-label="<title> in <place>">.
def careerplug_row(number: int, title: str, place: str, hours: str = "Full Time") -> str:
    return (f'<div><a aria-label="{title} in {place}" href="/jobs/{number}"><div class="row">'
            f'<div class="job-title col-sm-7"><span class="name">{title}</span></div>'
            f'<div class="job-location col-md-3"><div><span class=\'job-row-title\'>Location:</span>X</div></div>'
            f'<div class="job-type col-md-2"><div><span class=\'job-row-title hidden-md\'>Full / Part Time:</span>'
            f'{hours}</div></div></div></a></div>')


def careerplug_board(rows: str, *, name: str = "Birch Labs", following: int | None = None) -> str:
    pages = (f'<div class="pagination"><a rel="next" aria-label="Go to page: {following}" data-remote="true" '
             f'href="/jobs?page={following}">{following}</a></div>') if following else ""
    return (f"<html><head><title>{name}</title><script src='https://assets.careerplug.com/app.js'></script></head>"
            f"<body>{rows}{pages}</body></html>")


# Trakstar Hire: one RSS feed a board.
def trakstar_feed(name: str = "Birch Labs", account: str = "birchlabs") -> str:
    def item(code, title, city, kind):
        return (f"<item><title>{title}</title><link>http://{account}.hire.trakstar.com/jobs/{code}</link>"
                "<description>&lt;h2 id=\"job_meta\"&gt;&lt;p&gt;Location: Seattle&lt;/p&gt;&lt;/h2&gt;"
                "&lt;div id=\"job_description\"&gt;&lt;p&gt;Build fictional software.&lt;/p&gt;&lt;/div&gt;</description>"
                f"<guid>http://{account}.hire.trakstar.com/jobs/{code}</guid>"
                f"<job:locationCity>{city}</job:locationCity><job:locationState>WA</job:locationState>"
                "<job:locationCountry></job:locationCountry>"
                f"<job:positionType>{kind}</job:positionType></item>")

    return ('<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel '
            'xmlns:job="https://recruiterbox.com/rss/job/">'
            f"<title>Jobs at {name}</title><link>http://recruiterbox.com/jobfeeds/{account}</link>"
            + item("fk0abcd", "Software Engineer, New Grad", "Seattle", "full_time")
            + item("fk0wxyz", "Office Coordinator", "Tacoma", "part_time")
            + "<item><title>Elsewhere</title><link>http://otherco.hire.trakstar.com/jobs/fk0zzzz</link></item>"
            + "</channel></rss>")


# ApplicantStack: one table of openings, the columns the employer chose.
def applicantstack_board(name: str = "Birch Labs", account: str = "birchlabs") -> str:
    return (f"<html><head><title>Current Job Openings - {name}</title></head><body><table><thead><tr>"
            "<th>Title</th><th>Department</th><th>Location</th></tr></thead><tbody>"
            f'<tr class="oddrow"><td><a href="https://{account}.applicantstack.com/x/detail/a2abcdefgh12"> Software '
            "Engineer, New Grad </a></td><td>Engineering</td><td>Seattle, Washington</td></tr>"
            f'<tr class="evenrow"><td><a href="https://{account}.applicantstack.com/x/detail/a2zyxwvuts98">Office '
            "Coordinator</a></td><td>Operations</td><td>Remote</td></tr></tbody></table></body></html>")


# Freshteam: job cards on /jobs; the page names no company.
def freshteam_board() -> str:
    def card(code, slug, title, place):
        return (f'<a href="/jobs/{code}/{slug}" class="heading" data-portal-title="x" data-portal-location="{place}, '
                f'United States of America"><div class="row"><div class="job-list-info"><div class="job-title">{title}'
                f'</div></div><div class="job-location"><div class="location-info">{place}<br/>Full Time</div></div>'
                "</div></a>")

    return ("<html><head><title></title><link href='https://assets.freshteam.com/x.css'></head><body>"
            + card("AbCdEf123456", "software-engineer-new-grad", "Software Engineer, New Grad", "Seattle, Washington")
            + card("ZyXwVu654321", "office-coordinator", "Office Coordinator", "Tacoma, Washington")
            + "</body></html>")


# TriNet Hire: one table of postings; a posting's description in its job-descr block.
def trinethire_board(name: str = "Birch Labs", account: str = "40001-birch-labs") -> str:
    def row(number, slug, title, kind, place):
        return (f'<tr class="job" id="position_{number}"><td><a class="break-all-word" '
                f'href="/companies/{account}/jobs/{number}-{slug}">{title}</a></td><td class="type">{kind}</td>'
                f'<td class="location">{place}</td></tr>')

    return (f"<html><head><title>Careers at {name}</title></head><body><a href=\"/companies/{account}/jobs\">Jobs</a>"
            '<table class="job-list"><tbody class="sortable">'
            + row(50001, "software-engineer-new-grad", "Software Engineer, New Grad", "Full-time", "Seattle, WA")
            + row(50002, "office-coordinator", "Office Coordinator", "Part-time", "Remote")
            + "</tbody></table></body></html>")


def trinethire_posting(text: str = "Build fictional software. A bachelor's degree in computer science.") -> str:
    return (f'<html><h3 class="job-name">Software Engineer, New Grad</h3><div class="job-descr content"><p>{text}</p>'
            '</div><div class="apply">Apply</div></html>')


# Polymer: job list items; the header names the company.
def polymer_board(name: str = "Birch Labs", account: str = "birchlabs") -> str:
    def item(number, title, kind, place):
        return (f'<li class="job-list-item"><a class="job-list-item__link" href="https://jobs.polymer.co/{account}/{number}">'
                f'<div><h3 class="job-list-item__title">\n {title}\n </h3><ul class="job-list-item__traits">'
                f'<li><svg><path d="M1"></path></svg>\n {kind}\n</li><li><svg></svg> {place} </li></ul></div></a></li>')

    return (f'<html><head><title>Careers</title></head><body><header><a class="header__company" href="https://birch.example">'
            f'<div class="header__logo"></div><h1>\n {name}\n </h1></a></header><ul class="job-list">'
            + item(40001, "Software Engineer, New Grad", "Full-time", "Seattle, WA")
            + item(40002, "Office Coordinator", "Part-time", "Remote")
            + "</ul></body></html>")
