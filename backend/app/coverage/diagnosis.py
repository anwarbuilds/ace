"""Why ACE cannot reach a company, in words a person can act on.

Coverage could say that 154 companies were out of reach and could not
say why any of them were. That difference matters more than it sounds.
A list of names is a wall: nothing on it suggests what to do, and
nothing distinguishes the company that has moved to an ATS ACE cannot
read from the company whose careers page merely grew past the buffer
that read it.

Both of those were in that list. So were a dozen companies sitting on
Workday and SmartRecruiters, which ACE has been able to read for
months and had simply never thought to look for. Every one of them was
found by hand, one at a time, by reading pages and comparing them to
what the code did. This module exists so that the next round of it is
a query.

The outcomes are deliberately few. Free text cannot be grouped and an
enumeration would need a migration every time a new ATS appears, so
what is stored is a coarse outcome plus a sentence.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from backend.app.coverage.probing import (
    MAX_PAGES_PER_COMPANY,
    BoardCandidate,
    _fetch_json,
    _fetch_robots,
    _fetch_text,
    _pages_to_read,
    _post_json,
    board_belongs_to,
    board_jobs,
    candidate_for_token,
    careers_page_token,
    page_board_ref,
    ref_belongs_to,
    domain_candidates,
    find_eightfold_board,
    find_board,
    find_own_site_board,
    linked_board_belongs_to,
    own_careers_hosts,
    refuses_automation,
    page_claims_another_company,
    looks_like_a_parked_domain,
    page_names_company,
    workday_belongs_to,
)


# ACE reads a board or it does not. These are the ones it does not,
# and naming them is the point: "Rivian is on iCIMS" is a decision
# waiting to be made, where "Rivian is unreachable" is a shrug.
#
# Each is a real employer's real destination, found by reading the
# careers pages of companies the coverage report had written off.
FOREIGN_ATS = (
    (
        "iCIMS",
        r"[a-z0-9.-]+\.icims\.com",
    ),
    (
        "Phenom",
        r"phenompeople\.com|\.phenom\.com",
    ),
    (
        "SAP SuccessFactors",
        r"[a-z0-9-]+\.(?:successfactors|sapsf)"
        r"\.(?:com|eu)",
    ),
    (
        "Oracle Recruiting",
        r"[a-z0-9-]+\.oraclecloud\.com",
    ),
    (
        "Taleo",
        r"[a-z0-9-]+\.taleo\.net",
    ),
    (
        "Rippling",
        r"ats\.rippling\.com/[A-Za-z0-9_-]+",
    ),
    (
        "BambooHR",
        r"[a-z0-9-]+\.bamboohr\.com",
    ),
    (
        "Workable",
        r"apply\.workable\.com/[A-Za-z0-9_-]+",
    ),
    (
        "Jobvite",
        r"jobs\.jobvite\.com/[A-Za-z0-9_-]+",
    ),
    (
        "Paylocity",
        r"recruiting\.paylocity\.com/",
    ),
    (
        "Teamtailor",
        r"[a-z0-9-]+\.teamtailor\.com",
    ),
    # Its job list loads from a search that answers automated readers with
    # 403, and it publishes no sitemap (checked 2026-11-12, Corpay).
    (
        "Dayforce",
        r"jobs\.dayforcehcm\.com/[A-Za-z-]+/[A-Za-z0-9_-]+",
    ),
)


REACHED = "reached"

OTHER_ATS = "other_ats"

NO_POSTINGS = "no_postings"

REFUSED = "refused"

NO_BOARD_FOUND = "no_board_found"

SITE_UNREACHABLE = "site_unreachable"

# The site answered and refused. Distinct from SITE_UNREACHABLE on
# purpose: that one means "nothing answered, go and find the real
# domain", and this one means "the real domain is right here and will
# not serve a machine". Told the first way, the user goes looking for
# something that does not exist.
BLOCKED = "blocked"


@dataclass(
    frozen=True,
    slots=True,
)
class Diagnosis:
    """What stood between ACE and one company's jobs."""

    company: str

    outcome: str

    detail: str

    candidate: BoardCandidate | None = None


def foreign_ats_in(
    html: str,
) -> str | None:
    """Return the name of an ATS ACE cannot read, if the page uses one."""

    for name, pattern in FOREIGN_ATS:
        if re.search(
            pattern,
            html,
            re.IGNORECASE,
        ):
            return name

    return None


def diagnose(
    company: str,
    *,
    fetch=_fetch_json,
    fetch_text=_fetch_text,
    post=_post_json,
    refuses=refuses_automation,
    hosts: tuple[str, ...] = (),
) -> Diagnosis:
    """Find this company's board, or say what stopped it.

    Walks the same route as discovery and keeps what it learns on the
    way, rather than collapsing every failure into None. The order of
    the outcomes is the order of usefulness: a board is best, a named
    ATS is a decision, and "nothing found" is the only one that leaves
    a person with nowhere to start.
    """

    direct = find_board(
        company,
        fetch=fetch,
        fetch_text=fetch_text,
    )

    if direct is not None:
        return Diagnosis(
            company=company,
            outcome=REACHED,
            detail=direct.evidence,
            candidate=direct,
        )

    # Everything learned while walking the site, kept so that a
    # failure can say which kind of failure it was.
    saw_site = False

    # Kept so a failure can ask whether the site refused rather than
    # simply never answered.
    tried_hosts: list[str] = []

    saw_empty_board = ""

    saw_unverified = ""

    saw_foreign = ""

    budget = MAX_PAGES_PER_COMPANY

    # Sites that said they are this company, with the pages read there: an
    # own careers site is tried on them when no known board turns up (DIS-19).
    own_sites: list[tuple[str, list[str]]] = []

    # A website a lead names (a YC company's own, from its list) goes before
    # any address guessed from the name.
    hinted = [
        host.strip().lower()
        for host in hosts
        if host and host.strip()
    ]

    for host in dict.fromkeys(
        [
            *hinted,
            *domain_candidates(
                company
            ),
        ]
    ):
        if budget <= 0:
            break

        root = f"https://{host}"

        tried_hosts.append(
            host,
        )

        budget -= 1

        landing = fetch_text(
            root
        )

        if landing and (
            page_claims_another_company(
                company,
                landing,
            )
            or looks_like_a_parked_domain(
                landing
            )
        ):
            continue

        if landing:
            saw_site = True

        # Whether this site positively said it is this company, as
        # opposed to merely not saying it is somebody else.
        identified = bool(
            landing
        ) and page_names_company(
            company,
            landing,
        )

        site_pages = [landing] if landing else []

        for url in _pages_to_read(
            root,
            host,
            landing,
        ):
            if url != root:
                if budget <= 0:
                    break

                budget -= 1

            html = (
                landing
                if url == root
                else fetch_text(
                    url
                )
            )

            if not html:
                continue

            if page_claims_another_company(
                company,
                html,
            ):
                continue

            saw_site = True

            if html is not landing:
                site_pages.append(html)

            identified = (
                identified
                or page_names_company(
                    company,
                    html,
                )
            )

            ref, spent = page_board_ref(
                company,
                html,
                fetch_text=fetch_text,
                budget=budget,
            )

            budget -= spent

            if ref is None:
                if not saw_foreign:
                    saw_foreign = (
                        foreign_ats_in(
                            html
                        )
                        or ""
                    )

                continue

            jobs = board_jobs(
                ref,
                fetch=fetch,
                post=post,
                fetch_text=fetch_text,
            )

            if not jobs:
                saw_empty_board = (
                    f"{ref.source_type}"
                    f"/{ref.token}"
                )

                continue

            evidence = ref_belongs_to(
                company=company,
                ref=ref,
                jobs=jobs,
                fetch=fetch,
                fetch_text=fetch_text,
            )

            if evidence is None:
                saw_unverified = (
                    f"{ref.source_type}"
                    f"/{ref.token}"
                )

                continue

            return Diagnosis(
                company=company,
                outcome=REACHED,
                detail=(
                    evidence
                    + ", found on "
                    + url
                ),
                candidate=BoardCandidate(
                    company=company,
                    source_type=(
                        ref.source_type
                    ),
                    source_account=ref.token,
                    job_count=len(
                        jobs
                    ),
                    evidence=(
                        evidence
                        + ", found on "
                        + url
                    ),
                    source_host=(
                        ref.source_host
                    ),
                ),
            )

        if landing:
            by_domain = candidate_for_token(
                company,
                host,
                fetch=fetch,
                fetch_text=fetch_text,
            )

            if by_domain is not None:
                return Diagnosis(
                    company=company,
                    outcome=REACHED,
                    detail=by_domain.evidence,
                    candidate=by_domain,
                )

        if identified:
            own_sites.append((host, site_pages))
            # Their own site has been read. Further guesses are other
            # spellings of the same name, and at this point a match is
            # more likely to be a lookalike than a second site.
            break

    if saw_foreign:
        return Diagnosis(
            company=company,
            outcome=OTHER_ATS,
            detail=(
                f"Hires through {saw_foreign}, "
                "which ACE has no adapter for "
                "yet."
            ),
        )

    if saw_unverified:
        return Diagnosis(
            company=company,
            outcome=REFUSED,
            detail=(
                "Their careers page links "
                f"{saw_unverified}, which names "
                "a different company. Not "
                "subscribed: a board under the "
                "wrong name is harder to notice "
                "than a gap."
            ),
        )

    # Before concluding there is no board: Eightfold. Its boards live on
    # a host rather than behind a token, so the search above could never
    # have found one, and every company on it -- Microsoft among them --
    # came back "no board found". Tried last, because it costs several
    # requests per company and the token boards above are far more
    # common.
    # robots.txt comes through the same door as every other page this
    # function reads. In production that is the status-aware fetcher,
    # which can tell "no robots.txt" from "could not ask"; when a caller
    # has injected its own page fetcher -- every test does -- robots.txt
    # is read through that instead, so the probe never reaches the
    # network behind a caller's back. An injected fetcher returning ""
    # reads as "no rules", which is what an unanswered test URL means.
    eightfold = find_eightfold_board(
        company,
        list(
            domain_candidates(
                company
            )
        ),
        fetch=fetch,
        fetch_robots=(
            _fetch_robots
            if fetch_text is _fetch_text
            else (
                lambda host: fetch_text(
                    f"https://{host}/robots.txt"
                )
                or ""
            )
        ),
    )

    if eightfold is not None:
        return Diagnosis(
            company=company,
            outcome=REACHED,
            detail=eightfold.evidence,
            candidate=eightfold,
        )

    # Their own careers site, when it lists its jobs where a search engine
    # would find them: a sitemap its robots.txt allows, pages with JobPosting.
    own_reason = ""
    if own_sites:
        own, own_reason = find_own_site_board(
            company,
            [found for host, pages in own_sites for found in own_careers_hosts(host, pages)],
            fetch_text=fetch_text,
            fetch_robots=(
                _fetch_robots
                if fetch_text is _fetch_text
                else (lambda host: fetch_text(f"https://{host}/robots.txt") or "")
            ),
        )
        if own is not None:
            return Diagnosis(
                company=company,
                outcome=REACHED,
                detail=own.evidence,
                candidate=own,
            )

    if saw_empty_board:
        return Diagnosis(
            company=company,
            outcome=NO_POSTINGS,
            detail=(
                f"Board {saw_empty_board} is "
                "readable and currently has no "
                "public postings."
            ),
        )

    if saw_site:
        return Diagnosis(
            company=company,
            outcome=NO_BOARD_FOUND,
            detail=(
                "Their site was read and points "
                "at no job board ACE recognises. "
                "Usually a careers page that "
                "builds itself in the browser, "
                "or a board hosted in-house."
                + (
                    f" Its own careers site cannot be read: {own_reason}."
                    if own_reason
                    else ""
                )
            ),
        )

    # Nothing was read, which so far has meant "no site answered". It
    # can also mean the site answered with a refusal, and the two need
    # different things from the user, so the difference is worth one
    # extra request on a path that has already failed.
    refused_host = next(
        (
            host
            for host in tried_hosts
            if refuses(
                f"https://{host}"
            )
        ),
        "",
    )

    if refused_host:
        return Diagnosis(
            company=company,
            outcome=BLOCKED,
            detail=(
                f"{refused_host} answered and "
                "refused automated access. This "
                "is deliberate on their side and "
                "is respected rather than worked "
                "around, so their postings have "
                "to be found by hand."
            ),
        )

    return Diagnosis(
        company=company,
        outcome=SITE_UNREACHABLE,
        detail=(
            "No website answered for this name. "
            "The company may trade under another "
            "one, or publish on a domain nothing "
            "in the name suggests."
        ),
    )
