"""The polite gate: robots.txt, Content Signals, one request a second per site, one name. Fictional hosts only."""

from __future__ import annotations

import urllib.error
import urllib.request

import httpx
import pytest

from backend.app import polite
from backend.app.polite import Gate, parse, site_of


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.now += seconds


class Net:
    """What the network would answer, and every request that left."""

    def __init__(self, robots: dict[str, tuple[int, str, dict[str, str]] | Exception]) -> None:
        self.robots = robots
        self.sent: list[httpx.Request] = []

    def __call__(self, transport, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        if request.url.path == "/robots.txt":
            answer = self.robots.get(request.url.host, (404, "", {}))
            if isinstance(answer, Exception):
                raise answer
            status, body, headers = answer
            return httpx.Response(status, text=body, headers=headers, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)


def make(robots, **kwargs):
    clock = Clock()
    gate = Gate(clock=clock, sleep=clock.sleep, signer_factory=lambda: None, **kwargs)
    return gate, clock, Net(robots)


def send(gate, net, url, method="GET", headers=None):
    return gate.handle(None, httpx.Request(method, url, headers=headers or {}), net)


def pages(net):
    return [str(r.url) for r in net.sent if r.url.path != "/robots.txt"]


# -- robots.txt rules ---------------------------------------------------------

def test_a_disallowed_path_never_leaves_and_answers_a_local_403():
    gate, _, net = make({"api.example-jobs.test": (200, "User-agent: *\nDisallow: /v1/companies/\n", {})})
    response = send(gate, net, "https://api.example-jobs.test/v1/companies/acme/postings")
    assert response.status_code == 403
    assert response.headers["X-ACE-Gate"] == "robots"
    assert pages(net) == []


def test_an_allowed_path_is_sent_with_one_name():
    gate, _, net = make({"boards.example.test": (200, "User-agent: *\nDisallow: /private\n", {})})
    response = send(gate, net, "https://boards.example.test/v1/boards/acme/jobs", headers={"User-Agent": "something-else"})
    assert response.status_code == 200
    sent = [r for r in net.sent if r.url.path != "/robots.txt"]
    assert sent[0].headers["User-Agent"] == polite.USER_AGENT
    robots = [r for r in net.sent if r.url.path == "/robots.txt"]
    assert robots and robots[0].headers["User-Agent"] == polite.USER_AGENT


def test_a_group_naming_ace_wins_over_the_star_group():
    text = "User-agent: *\nAllow: /\n\nUser-agent: ACE\nDisallow: /jobs\n"
    assert not parse(text).allows("/jobs/1")
    assert parse(text).allows("/about")
    other = "User-agent: *\nDisallow: /jobs\n\nUser-agent: OtherBot\nAllow: /\n"
    assert not parse(other).allows("/jobs/1")


def test_longest_rule_wins_and_allow_wins_a_tie():
    text = "User-agent: *\nDisallow: /jobs\nAllow: /jobs/public\nDisallow: /x$\nAllow: /x$\n"
    rules = parse(text)
    assert not rules.allows("/jobs/2")
    assert rules.allows("/jobs/public/2")
    assert rules.allows("/x")


def test_wildcards_and_the_query_string_count():
    rules = parse("User-agent: *\nDisallow: /*?page=\nDisallow: /*.json$\n")
    assert not rules.allows("/search?page=2")
    assert rules.allows("/search")
    assert not rules.allows("/feed/jobs.json")
    assert rules.allows("/feed/jobs.json?x=1")


def test_robots_is_read_once_a_day_per_host():
    gate, clock, net = make({"careers.example.test": (200, "User-agent: *\nAllow: /\n", {})})
    send(gate, net, "https://careers.example.test/a")
    send(gate, net, "https://careers.example.test/b")
    assert [r.url.path for r in net.sent].count("/robots.txt") == 1
    clock.now += 24 * 3600 + 1
    send(gate, net, "https://careers.example.test/c")
    assert [r.url.path for r in net.sent].count("/robots.txt") == 2


def test_a_robots_file_answering_4xx_has_no_rules():
    gate, _, net = make({"api.example.test": (401, "", {})})
    assert send(gate, net, "https://api.example.test/posting-api/job-board/acme").status_code == 200


def test_an_unreachable_robots_file_means_nothing_is_read_until_it_answers():
    gate, clock, net = make({"slow.example.test": (503, "", {})})
    response = send(gate, net, "https://slow.example.test/jobs")
    assert response.status_code == 429 and response.headers["X-ACE-Gate"] == "robots-unreachable"
    assert pages(net) == []
    net.robots["slow.example.test"] = httpx.ConnectTimeout("no answer")
    clock.now += 601
    assert send(gate, net, "https://slow.example.test/jobs").status_code == 429
    net.robots["slow.example.test"] = (200, "User-agent: *\nAllow: /\n", {})
    clock.now += 601
    assert send(gate, net, "https://slow.example.test/jobs").status_code == 200


def test_a_copy_read_earlier_is_followed_while_the_robots_file_is_unreachable():
    gate, clock, net = make({"site.example.test": (200, "User-agent: *\nDisallow: /closed\n", {})})
    assert send(gate, net, "https://site.example.test/open").status_code == 200
    net.robots["site.example.test"] = (500, "", {})
    clock.now += 24 * 3600 + 1
    assert send(gate, net, "https://site.example.test/open").status_code == 200
    assert send(gate, net, "https://site.example.test/closed").status_code == 403


def test_robots_redirects_are_followed():
    gate, _, net = make({
        "old.example.test": (301, "", {"Location": "https://new.example.test/robots.txt"}),
        "new.example.test": (200, "User-agent: *\nDisallow: /\n", {}),
    })
    assert send(gate, net, "https://old.example.test/jobs").status_code == 403


# -- Content Signals ------------------------------------------------------------

def test_content_signal_search_no_is_a_refusal():
    text = "User-Agent: *\nContent-Signal: search=no, ai-train=no\nAllow: /\n"
    gate, _, net = make({"cf.example.test": (200, text, {})})
    response = send(gate, net, "https://cf.example.test/careers/1")
    assert response.status_code == 403 and response.headers["X-ACE-Gate"] == "content-signal"
    assert pages(net) == []


def test_cloudflares_managed_signals_allow_acees_search_like_use():
    text = ("# As a condition of accessing this website, you agree to abide by the following content signals\n"
            "User-Agent: *\nContent-Signal: search=yes,ai-train=no\nAllow: /\n")
    rules = parse(text)
    assert rules.signal("search") == "yes" and rules.signal("ai-train") == "no"
    gate, _, net = make({"cf.example.test": (200, text, {})})
    assert send(gate, net, "https://cf.example.test/careers/1").status_code == 200


def test_a_signal_before_any_group_applies_to_everyone():
    assert parse("Content-Signal: search=no\nUser-agent: *\nAllow: /\n").signal("search") == "no"


# -- pace -----------------------------------------------------------------------

def test_one_request_a_second_to_one_site():
    gate, clock, net = make({"api.example-ats.test": (404, "", {})})
    for n in range(4):
        send(gate, net, f"https://api.example-ats.test/boards/{n}")
    # the robots read takes the first turn, then one request a second
    assert sum(clock.slept) == pytest.approx(4.0)


def test_every_tenant_of_one_platform_counts_as_one_site():
    assert site_of("fis.wd5.myworkdayjobs.com") == site_of("acme.wd1.myworkdayjobs.com") == "myworkdayjobs.com"
    assert site_of("careers.example.co.uk") == "example.co.uk"
    assert site_of("127.0.0.1") == "127.0.0.1"
    gate, clock, net = make({})
    send(gate, net, "https://alpha.wd5.myworkdayjobs.test/a")
    before = sum(clock.slept)
    send(gate, net, "https://beta.wd5.myworkdayjobs.test/b")
    assert sum(clock.slept) > before


def test_different_sites_do_not_wait_for_each_other():
    gate, clock, net = make({})
    send(gate, net, "https://one.example-a.test/x")
    waited = sum(clock.slept)
    send(gate, net, "https://one.example-b.test/x")
    # example-b waits only its own second after reading its robots file, never behind example-a
    assert sum(clock.slept) == pytest.approx(waited + 1.0)


def test_crawl_delay_slows_a_site_further():
    gate, clock, net = make({"api.example-lever.test": (200, "User-agent: *\nCrawl-delay: 5\n", {})})
    send(gate, net, "https://api.example-lever.test/a")
    start = sum(clock.slept)
    send(gate, net, "https://api.example-lever.test/b")
    assert sum(clock.slept) - start == pytest.approx(5.0)


def test_a_turn_too_far_off_is_not_waited_for():
    gate, clock, net = make({"huge.example.test": (200, "User-agent: *\nCrawl-delay: 120\n", {})}, max_wait=30)
    assert send(gate, net, "https://huge.example.test/a").status_code == 200
    response = send(gate, net, "https://huge.example.test/b")
    assert response.status_code == 429 and response.headers["X-ACE-Gate"] == "pace"
    assert len(pages(net)) == 1


# -- what passes untouched ------------------------------------------------------

def test_owner_calls_with_credentials_and_ace_itself_pass_untouched():
    gate, clock, net = make({})
    send(gate, net, "https://gmail.googleapis.com/gmail/v1/users/me/messages", headers={"Authorization": "Bearer x"})
    send(gate, net, "https://api.resend.com/emails", method="POST", headers={"Authorization": "Bearer y"})
    send(gate, net, "http://127.0.0.1:8000/api/bot/key-directory")
    send(gate, net, "https://ace.opik.net/healthz")
    assert all(r.url.path != "/robots.txt" for r in net.sent)
    assert clock.slept == []
    assert "ace" not in net.sent[0].headers.get("User-Agent", "").lower()


def test_a_credential_never_lets_a_reader_past_robots():
    for name in ("Authorization", "X-Api-Key"):
        gate, _, net = make({"api.example-jobs.test": (200, "User-agent: *\nDisallow: /\n", {})})
        refused = send(gate, net, "https://api.example-jobs.test/jobs", headers={name: "made-up"})
        assert refused.headers["X-ACE-Gate"] == "robots" and pages(net) == []


def test_every_request_is_signed_when_a_key_is_set():
    class Signer:
        def request_headers(self, target):
            return {"Signature-Agent": '"https://ace.example"', "Signature-Input": "sig1=()", "Signature": "sig1=:x:"}

    clock = Clock()
    gate = Gate(clock=clock, sleep=clock.sleep, signer_factory=lambda: Signer())
    net = Net({})
    gate.handle(None, httpx.Request("GET", "https://jobs.example.test/1"), net)
    assert all("Signature" in r.headers and "Signature-Agent" in r.headers for r in net.sent)


def test_install_wraps_real_transports_only_and_undoes():
    polite.uninstall()
    original = httpx.HTTPTransport.handle_request
    gate = polite.install(Gate(signer_factory=lambda: None))
    try:
        assert httpx.HTTPTransport.handle_request is not original
        assert polite.install() is gate
        mocked = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=r.headers.get("User-Agent", ""))))
        assert mocked.get("https://jobs.example.test/x", headers={"User-Agent": "test"}).text == "test"
    finally:
        polite.uninstall()
    assert httpx.HTTPTransport.handle_request is original


def test_urllib_readers_go_through_the_same_gate():
    gate, clock, net = make({"probe.example.test": (200, "User-agent: *\nDisallow: /closed\n", {})})
    gate.original = net
    gate._own = object()
    handler = polite._UrllibGate(gate)
    request = urllib.request.Request("https://probe.example.test/open", headers={"User-Agent": "old"})
    handler.https_request(request)
    assert request.unredirected_hdrs["User-agent"] == polite.USER_AGENT
    with pytest.raises(urllib.error.HTTPError) as refused:
        handler.https_request(urllib.request.Request("https://probe.example.test/closed"))
    assert refused.value.code == 403


def test_a_bot_check_stops_the_whole_site_for_a_day():
    class Challenging(Net):
        def __call__(self, transport, request):
            if request.url.path != "/robots.txt":
                self.sent.append(request)
                return httpx.Response(429, headers={"cf-mitigated": "challenge"}, request=request)
            return super().__call__(transport, request)

    clock = Clock()
    gate = Gate(clock=clock, sleep=clock.sleep, signer_factory=lambda: None)
    net = Challenging({})
    assert gate.handle(None, httpx.Request("GET", "https://a.example-cf.test/jobs"), net).status_code == 429
    second = gate.handle(None, httpx.Request("GET", "https://b.example-cf.test/jobs"), net)
    assert second.status_code == 429 and second.headers["X-ACE-Gate"] == "bot-check"
    assert len(pages(net)) == 1
    clock.now += 24 * 3600 + 1
    gate.handle(None, httpx.Request("GET", "https://b.example-cf.test/jobs"), net)
    assert len(pages(net)) == 2


def test_a_bot_check_on_robots_txt_stops_the_site_and_readers_see_it_as_one():
    gate, clock, net = make({"tenant.wd5.example-wd.test": (429, "", {"cf-mitigated": "challenge"})})
    response = send(gate, net, "https://tenant.wd5.example-wd.test/wday/cxs/tenant/site/jobs", method="POST")
    assert response.status_code == 429 and response.headers["cf-mitigated"] == "challenge"
    again = send(gate, net, "https://other.wd5.example-wd.test/site/siteMap.xml")
    assert again.status_code == 429 and again.headers["cf-mitigated"] == "challenge"
    assert again.headers["X-ACE-Gate"] == "bot-check"
    assert pages(net) == [] and len(net.sent) == 1


# -- content use and "slow down" answers (2026-12-15, after Cloudflare's review) --------------------------------

def test_content_signal_use_immediate_is_a_refusal_because_ace_keeps_a_copy():
    text = "User-Agent: *\nContent-signal: search=yes, ai-train=no, use=immediate\nAllow: /\n"
    gate, _, net = make({"cf.example.test": (200, text, {})})
    response = send(gate, net, "https://cf.example.test/careers/1")
    assert response.status_code == 403 and response.headers["X-ACE-Gate"] == "content-signal"
    assert pages(net) == []


def test_cloudflares_managed_block_with_use_reference_allows_ace():
    text = ("User-Agent: *\nContent-signal: search=yes, ai-train=no, use=reference\nAllow: /\n\n"
            "User-agent: GPTBot\nDisallow: /\n\nUser-agent: CCBot\nDisallow: /\n")
    gate, _, net = make({"cf.example.test": (200, text, {})})
    assert send(gate, net, "https://cf.example.test/careers/1").status_code == 200


class Answers(Net):
    """Pages answer with the status and headers queued for them, then 200."""

    def __init__(self, robots, queued):
        super().__init__(robots)
        self.queued = queued

    def __call__(self, transport, request):
        if request.url.path == "/robots.txt":
            return super().__call__(transport, request)
        self.sent.append(request)
        status, headers = self.queued.pop(0) if self.queued else (200, {})
        return httpx.Response(status, headers=headers, request=request)


def answering(queued):
    clock = Clock()
    gate = Gate(clock=clock, sleep=clock.sleep, signer_factory=lambda: None, wall_clock=lambda: 1_800_000_000.0)
    return gate, clock, Answers({}, queued)


def test_too_many_requests_pauses_the_whole_site_for_as_long_as_it_asks():
    gate, clock, net = answering([(429, {"Retry-After": "120"})])
    assert send(gate, net, "https://api.example-ats.test/boards/a").status_code == 429
    # another board on the same site does not go: a local "wait" answer instead
    later = send(gate, net, "https://api.example-ats.test/boards/b")
    assert later.status_code == 429 and later.headers["X-ACE-Gate"] == "pace"
    assert pages(net) == ["https://api.example-ats.test/boards/a"]
    # other sites are not held up
    assert send(gate, net, "https://other-ats.test/boards/c").status_code == 200
    clock.now += 121
    assert send(gate, net, "https://api.example-ats.test/boards/b").status_code == 200
    assert pages(net)[-1] == "https://api.example-ats.test/boards/b"


def test_unavailable_without_a_time_pauses_a_minute_doubling_while_it_repeats():
    gate, clock, net = answering([(503, {}), (503, {}), (200, {}), (503, {})])
    site = "api.example-ats.test"
    starts = []
    for n in range(4):
        before = clock.now
        response = send(gate, net, f"https://{site}/boards/{n}")
        while response.headers.get("X-ACE-Gate") == "pace":  # waited past the limit: try again later
            clock.now += 30
            response = send(gate, net, f"https://{site}/boards/{n}")
        starts.append(round(clock.now - before))
    # first 503 pauses 60 s, the second 120 s, a good answer ends the doubling, so the next 503 is a minute again
    assert len(pages(net)) == 4
    assert gate._next[site_of(site)] - clock.now == pytest.approx(60, abs=1)
    assert starts[1] >= 60 and starts[2] >= 120


def test_retry_after_as_a_date_counts_and_is_kept_whole_up_to_a_day():
    two_hours = "Fri, 15 Jan 2027 10:00:00 GMT"
    gate, clock, net = answering([(429, {"Retry-After": two_hours})])
    gate.wall_clock = lambda: polite.email.utils.parsedate_to_datetime(two_hours).timestamp() - 7200
    send(gate, net, "https://api.example-ats.test/boards/a")
    assert gate._next["example-ats.test"] - clock.now == pytest.approx(7200)
    gate.note_answer("api.example-week.test", 429, {"retry-after": str(7 * 86400)})
    assert gate._paused_for("example-week.test") == pytest.approx(86400)
    assert gate._retry_after("90") == 90 and gate._retry_after("soon") is None


def test_a_bot_check_429_stops_for_a_day_not_a_minute():
    gate, clock, net = answering([(429, {"cf-mitigated": "challenge", "Retry-After": "5"})])
    send(gate, net, "https://tenant.example-wd.test/jobs")
    clock.now += 3600
    again = send(gate, net, "https://tenant.example-wd.test/jobs")
    assert again.headers["X-ACE-Gate"] == "bot-check" and len(pages(net)) == 1


def test_urllib_answers_reach_the_gate_too():
    gate, clock, net = make({"probe.example.test": (404, "", {})})

    class Response:
        headers = polite._message({"Retry-After": "300"})

        def getcode(self):
            return 429

    handler = polite._UrllibGate(gate)
    request = urllib.request.Request("https://probe.example.test/open")
    assert isinstance(handler.https_response(request, Response()), Response)
    assert gate._next["example.test"] - clock.now == pytest.approx(300)


# -- shared platform stops and the second look after a turn (2026-12-16) ----------------------------------------

class Stop:
    """A platform's own stop, as scheduling/holds.PlatformHold offers it to the gate."""

    def __init__(self, clock, seconds=0.0):
        self.clock = clock
        self.until = clock.now + seconds
        self.bot_checks = 0

    def remaining(self):
        return max(0.0, self.until - self.clock.now)

    def stop_after_bot_check(self):
        self.bot_checks += 1
        self.until = max(self.until, self.clock.now + 86400)
        return 86400


def test_a_shared_platform_stop_keeps_every_reader_and_robots_txt_off_the_site():
    gate, clock, net = make({})
    gate.share_hold(("example-wd.test",), Stop(clock, seconds=3600))
    response = send(gate, net, "https://rli.wd1.example-wd.test/en-US/careers/job/1")
    assert response.status_code == 429 and response.headers["X-ACE-Gate"] == "held"
    # not a bot check of its own: a reader that keeps the stop must not count one
    assert "cf-mitigated" not in response.headers
    assert net.sent == []  # robots.txt was not asked either
    assert send(gate, net, "https://other-site.test/jobs").status_code == 200
    clock.now += 3601
    assert send(gate, net, "https://rli.wd1.example-wd.test/en-US/careers/job/1").status_code == 200


def test_a_bot_check_on_a_shared_site_is_written_into_that_stop():
    gate, clock, net = answering([(429, {"cf-mitigated": "challenge"})])
    stop = Stop(clock)
    gate.share_hold(("example-wd.test",), stop)
    send(gate, net, "https://tenant.wd5.example-wd.test/jobs")
    assert stop.bot_checks == 1 and stop.remaining() == 86400
    assert gate._held == {}  # kept once, where a restart finds it
    again = send(gate, net, "https://tenant.wd5.example-wd.test/jobs")
    assert again.headers["X-ACE-Gate"] == "held" and len(pages(net)) == 1


def test_urllib_readers_respect_a_shared_stop_before_robots_txt():
    gate, clock, net = make({})
    gate.original = net
    gate._own = object()
    gate.share_hold(("example-wd.test",), Stop(clock, seconds=600))
    with pytest.raises(urllib.error.HTTPError) as refused:
        polite._UrllibGate(gate).https_request(urllib.request.Request("https://acme.wd1.example-wd.test/x"))
    assert refused.value.code == 429 and net.sent == []


def test_a_request_that_waited_its_turn_does_not_go_after_a_slow_down():
    gate, clock, net = answering([])
    send(gate, net, "https://apply.example-ats.test/a")  # robots, then a; the next turn is a second away

    def sleep_while_the_site_says_wait(seconds):
        # the answer to a request sent earlier arrives while this one waits
        gate.note_answer("apply.example-ats.test", 429, {"Retry-After": "3600"})
        clock.sleep(seconds)

    gate.sleep = sleep_while_the_site_says_wait
    waited = send(gate, net, "https://apply.example-ats.test/b")
    assert waited.status_code == 429 and waited.headers["X-ACE-Gate"] == "pace"
    assert pages(net) == ["https://apply.example-ats.test/a"]


def test_a_request_that_waited_its_turn_does_not_go_once_a_stop_began():
    gate, clock, net = answering([])
    stop = Stop(clock)
    gate.share_hold(("example-wd.test",), stop)
    send(gate, net, "https://tenant.wd5.example-wd.test/a")

    def sleep_while_a_stop_begins(seconds):
        stop.until = clock.now + 600
        clock.sleep(seconds)

    gate.sleep = sleep_while_a_stop_begins
    waited = send(gate, net, "https://tenant.wd5.example-wd.test/b")
    assert waited.headers["X-ACE-Gate"] == "held" and len(pages(net)) == 1


def test_workdays_real_stop_object_works_as_a_shared_stop():
    from backend.app.scheduling.holds import PlatformHold

    gate, clock, net = answering([(429, {"cf-mitigated": "challenge"})])
    hold = PlatformHold(clock=clock)
    gate.share_hold(("example-wd.test",), hold)
    send(gate, net, "https://tenant.wd5.example-wd.test/jobs")
    assert hold.held() and hold.checks_in_row() == 1 and hold.lasting_until() is not None
    assert send(gate, net, "https://tenant.wd5.example-wd.test/jobs").headers["X-ACE-Gate"] == "held"
    clock.now += 86401
    assert not hold.held()
    assert send(gate, net, "https://tenant.wd5.example-wd.test/jobs").status_code == 200


# -- a site that challenges again is left longer, and its stop survives restarts (2026-12-16) -------------------

def test_a_site_that_challenges_again_is_left_twice_as_long_up_to_30_days():
    gate, clock, net = answering([(429, {"cf-mitigated": "challenge"})] * 8)
    recorded = []
    gate.record_hold = lambda site, until, checks: recorded.append((site, checks))
    held = []
    for _ in range(7):
        send(gate, net, "https://www.example-cf.test/")
        held.append(round(gate._held_for("example-cf.test") / 86400))
        clock.now += gate._held_for("example-cf.test") + 1
    assert held == [1, 2, 4, 8, 16, 30, 30]
    assert recorded[:3] == [("example-cf.test", 1), ("example-cf.test", 2), ("example-cf.test", 3)]


def test_a_bot_check_answering_a_request_sent_before_the_stop_is_not_counted_again():
    gate, clock, net = answering([(429, {"cf-mitigated": "challenge"})])
    send(gate, net, "https://www.example-cf.test/")
    gate.note_answer("www.example-cf.test", 429, {"cf-mitigated": "challenge"})
    assert gate._checks["example-cf.test"] == 1 and round(gate._held_for("example-cf.test")) == 86400


def test_a_plain_answer_after_the_stop_resets_the_count_and_records_it():
    gate, clock, net = answering([(429, {"cf-mitigated": "challenge"}), (200, {})])
    recorded = []
    gate.record_hold = lambda site, until, checks: recorded.append(checks)
    send(gate, net, "https://www.example-cf.test/")
    clock.now += 86401
    assert send(gate, net, "https://www.example-cf.test/").status_code == 200
    assert "example-cf.test" not in gate._checks and recorded == [1, 0]


def test_a_stop_read_back_after_a_restart_holds_and_keeps_its_count():
    from datetime import datetime, timedelta, timezone

    gate, clock, net = answering([(429, {"cf-mitigated": "challenge"})])
    now = datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc)
    assert gate.restore_hold("example-cf.test", now + timedelta(hours=5), 2, now=now)
    assert send(gate, net, "https://www.example-cf.test/").headers["X-ACE-Gate"] == "bot-check" and pages(net) == []
    # an ended stop keeps only its count, so the next check doubles from it
    assert not gate.restore_hold("other-cf.test", now - timedelta(hours=1), 3, now=now)
    send(gate, net, "https://www.other-cf.test/")
    assert gate._checks["other-cf.test"] == 4 and round(gate._held_for("other-cf.test") / 86400) == 8


def test_a_failed_write_never_lifts_the_stop():
    gate, clock, net = answering([(429, {"cf-mitigated": "challenge"})])

    def broken(site, until, checks):
        raise RuntimeError("database away")

    gate.record_hold = broken
    send(gate, net, "https://www.example-cf.test/")
    assert gate._held_for("example-cf.test") > 0


# -- checked against every sentence of /bot (2026-12-23, after Cloudflare's review) ------------------------------

def test_a_byte_order_mark_does_not_hide_the_first_group():
    # Some editors save robots.txt with one; the first line then read as an unknown field and its rules were lost.
    assert not parse("\ufeffUser-agent: *\nDisallow: /\n").allows("/jobs")
    assert parse("\ufeffUser-agent: *\nContent-Signal: search=no\nAllow: /\n").signal("search") == "no"
    gate, _, net = make({"www.example-bom.test": (200, "\ufeffUser-agent: *\nDisallow: /\n", {})})
    assert send(gate, net, "https://www.example-bom.test/jobs").headers["X-ACE-Gate"] == "robots" and pages(net) == []


def test_a_path_is_the_same_path_however_it_is_percent_encoded():
    for rule in ("/caf%C3%A9", "/caf%c3%a9", "/caf\u00e9"):
        rules = parse(f"User-agent: *\nDisallow: {rule}\n")
        assert not rules.allows("/caf%C3%A9/jobs") and not rules.allows("/caf%c3%a9/jobs")
        assert rules.allows("/cafe/jobs")
    assert not parse("User-agent: *\nDisallow: /~team\n").allows("/%7Eteam")
    # An encoded slash is not a slash; an encoded star or dollar in a rule is that character, not a wildcard.
    assert parse("User-agent: *\nDisallow: /a/b\n").allows("/a%2Fb")
    literal = parse("User-agent: *\nDisallow: /file-%2A.html\nDisallow: /cost%24\n")
    assert not literal.allows("/file-*.html") and literal.allows("/file-1.html")
    assert not literal.allows("/cost$5") and literal.allows("/cost5")


def test_the_name_in_directories_names_ace_too_and_other_bots_do_not():
    assert not parse("User-agent: ace job reader\nDisallow: /\n").allows("/jobs")
    assert not parse("User-agent: ACE/0.1\nDisallow: /\n").allows("/jobs")
    assert parse("User-agent: acebot\nDisallow: /\n\nUser-agent: ace-crawler\nDisallow: /\n").allows("/jobs")


@pytest.mark.parametrize(
    "answer", [(429, {"retry-after": "3600"}), (403, {"cf-mitigated": "challenge"})], ids=["slow-down", "bot-check"]
)
def test_a_robots_request_that_waited_its_turn_does_not_go_once_the_site_said_stop(answer):
    gate, clock, net = make({})
    send(gate, net, "https://one.example-ats.test/a")
    sent = len(net.sent)

    def sleep_while_the_site_answers(seconds):
        gate.note_answer("one.example-ats.test", *answer)
        clock.sleep(seconds)

    gate.sleep = sleep_while_the_site_answers
    assert send(gate, net, "https://two.example-ats.test/b").status_code == 429
    assert len(net.sent) == sent


def test_a_robots_redirect_never_reaches_a_stopped_site():
    gate, _, net = make({"careers.example.test": (301, "", {"location": "https://www.example-cf.test/robots.txt"})})
    gate.note_answer("www.example-cf.test", 403, {"cf-mitigated": "challenge"})
    assert send(gate, net, "https://careers.example.test/jobs").status_code == 429
    assert [r.url.host for r in net.sent] == ["careers.example.test"]


def test_a_stop_another_program_wrote_down_is_kept_within_seconds():
    from datetime import datetime, timedelta, timezone

    gate, clock, net = make({})
    written, looks = {}, []

    def look():
        looks.append(clock.now)
        for site, until in written.items():
            gate.restore_hold(site, until, 1)

    gate.read_stops = look
    assert send(gate, net, "https://www.example-cf.test/a").status_code == 200
    written["example-cf.test"] = datetime.now(timezone.utc) + timedelta(hours=20)
    clock.now += polite.STOPS_FRESH_SECONDS
    assert send(gate, net, "https://www.example-cf.test/b").headers["X-ACE-Gate"] == "bot-check"
    assert pages(net) == ["https://www.example-cf.test/a"]
    send(gate, net, "https://www.example-cf.test/c")
    assert len(looks) == 2  # not asked again within STOPS_FRESH_SECONDS


def test_stops_that_cannot_be_read_never_lift_its_own():
    gate, _, net = make({})
    gate.note_answer("www.example-cf.test", 403, {"cf-mitigated": "challenge"})

    def broken():
        raise RuntimeError("database away")

    gate.read_stops = broken
    assert send(gate, net, "https://www.example-cf.test/").headers["X-ACE-Gate"] == "bot-check" and net.sent == []


def test_every_script_that_reads_sites_goes_through_the_gate():
    from pathlib import Path
    import re

    reads = re.compile(r"urlopen\(|httpx\.(Client|get|post|request|stream)\(|build_default_source_dispatcher\(|find_board\b"
                       r"|find_board_via_careers_page\b|\bdiagnose\b")
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    readers = {path.name: path.read_text() for path in scripts.glob("*.py") if reads.search(path.read_text())}
    assert {"run_scheduler.py", "register_network_boards.py", "discover_boards.py", "coverage_benchmark.py",
            "collect_city_networks.py", "discover_sources.py", "probe_coverage.py"} <= set(readers)
    assert [name for name, text in readers.items()
            if "join_gate(SessionLocal)" not in text and "share_stops(gate" not in text] == []
