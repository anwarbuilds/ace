"""A person's dated reading of each hiring platform's terms.

No program can judge terms, so this is written by hand. It is a note for the
owner, not legal advice. A platform with no entry shows as "Not read", never
as allowed. Only robots.txt ever stops a read: terms are for the owner to weigh.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class PlatformTerms:
    # "allowed": the platform publishes this route for public use.
    # "restricted": its terms limit automated reading; the owner decides.
    # "unclear": the terms do not settle it.
    verdict: str

    note: str

    url: str

    reviewed_on: date

    recheck_on: date


_REVIEWED = date(2026, 11, 5)

_RECHECK = date(2027, 5, 5)


def _reading(verdict: str, note: str, url: str) -> PlatformTerms:
    return PlatformTerms(verdict, note, url, _REVIEWED, _RECHECK)


def _chat10(note: str, url: str) -> PlatformTerms:
    return PlatformTerms("unclear", note, url, date(2026, 12, 6), date(2027, 6, 6))


# Only what was actually read. Greenhouse, Oracle, Eightfold, employers' own
# sites and their posting pages have no entry, so they say "Not read".
TERMS: dict[str, PlatformTerms] = {
    "lever": _reading(
        "allowed",
        'Its developer docs say published postings are public and "may be scraped by third parties". '
        "Its terms page could not be found.",
        "https://github.com/lever/postings-api",
    ),
    "ashby": _reading(
        "unclear",
        "Publishes this API for job boards. Its terms govern customers and say nothing about reading public boards.",
        "https://developers.ashbyhq.com/docs/public-job-posting-api",
    ),
    "smartrecruiters": _reading(
        "unclear",
        "Its docs describe the posting API with a key, and ACE reads it without one. Its terms could not be read.",
        "https://developers.smartrecruiters.com/docs/posting-api",
    ),
    "workable": _reading(
        "unclear",
        "Its terms govern customers and forbid harvesting candidates. They say nothing about reading public listings.",
        "https://www.workable.com/terms",
    ),
    "workday": _reading(
        "restricted",
        "Its site terms bar scraping Workday's own sites and APIs, and ignoring robots. "
        "They do not mention customers' career sites, which is where ACE reads.",
        "https://www.workday.com/en-us/legal/site-terms.html",
    ),
    "gem": _reading(
        "unclear",
        "Its terms govern customers and say nothing about reading public boards.",
        "https://www.gem.com/terms",
    ),
    "avature": _reading(
        "unclear",
        "Its terms bar mirroring avature.net's own content. They do not mention employers' career sites.",
        "https://www.avature.net/terms-of-use/",
    ),
    "jibe": _reading(
        "unclear",
        "iCIMS's terms bar robots on icims.com and its subdomains. "
        "They do not mention employers' own career sites, which is where ACE reads.",
        "https://www.icims.com/legal/terms-of-use/",
    ),
    "feed": _reading(
        "unclear",
        "GitHub's policy limits scraping, and ACE reads one public file there. "
        "RippleMatch's terms could not be found.",
        "https://docs.github.com/en/site-policy/acceptable-use-policies/github-acceptable-use-policies",
    ),
    # Chat 10 (DIS-09 part 3), read 2026-12-06.
    "applicantpro": _chat10(
        "isolved's website terms forbid copying isolvedhcm.com. They say nothing about reading public job pages.",
        "https://www.isolvedhcm.com/terms-of-use",
    ),
    "careerplug": _chat10(
        "Its terms govern customers and users. They say nothing about reading public job pages.",
        "https://www.careerplug.com/terms-of-service/",
    ),
    "trakstar": _chat10(
        "Its terms bar its clients from screen scraping. They say nothing about visitors reading public boards.",
        "https://www.trakstar.com/terms/",
    ),
    "applicantstack": _chat10(
        "Swipeclock's terms govern customers. They say nothing about reading public job pages.",
        "https://www3.swipeclock.com/terms-of-use/",
    ),
    "freshteam": _chat10(
        "Freshworks' website terms forbid copying its sites for distribution. They do not mention automated reading.",
        "https://www.freshworks.com/site-terms/",
    ),
    "trinethire": _chat10(
        "TriNet's terms forbid scraping trinet.com. The board site's robots.txt allows search use.",
        "https://www.trinet.com/terms-of-use",
    ),
    "polymer": _chat10(
        "Its terms forbid automated tools that impair the service. They say nothing else about reading public boards.",
        "https://www.polymer.co/terms",
    ),
}
