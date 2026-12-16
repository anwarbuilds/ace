"""Every request ACE sends to someone else's site passes through here.

Why (2026-12-15). Cloudflare declined to list ACE as a verified bot, naming
robots.txt compliance, Content Signals and request rates. Measured that day:
robots.txt was asked only when a board was first added, never again, so 155
SmartRecruiters boards kept being read on a host whose robots.txt disallows
the path; nothing read the Content-Signal lines Cloudflare's sites carry; and
nothing limited how fast one site was asked (6,335 requests in an hour to
Ashby's API, 318 in its busiest minute, 252 in one minute to one employer's
careers site, a "too many requests" from another). ACE also went by five
names, and signed only its Workday requests.

What every request now does, in this order, before it leaves:

1. It goes by one name, ``USER_AGENT``, which links to the page describing
   the reader, and carries ACE's Web Bot Auth signature when a key is set.
2. ACE reads the host's robots.txt first (kept for a day, under ACE's own
   name) and follows it as RFC 9309 says: the group naming ``ace``, else
   ``*``; the longest matching rule decides, Allow winning a tie; a robots
   file that answers 4xx (other than 429) has no rules; one that cannot be
   reached (5xx, 429, no answer) means nothing may be read until it can,
   unless ACE holds a copy read within the last 30 days.
3. Content Signals: ACE's only use of what it reads is search-like (a
   private index of postings, shown to its one user with a link back to the
   employer), so ``search=no`` is a refusal. ACE never puts what it reads
   into an AI model (``ai-input``) or trains one (``ai-train``), so those
   signals need nothing more from the reader.
4. At most one request a second to one site (its registrable domain, so
   every Workday career site counts as one site), slower when the site's
   robots.txt sets a Crawl-delay.
5. When a site answers "too many requests" (429) or "unavailable" (503),
   nothing more goes to that whole site for as long as its Retry-After asks
   (at most an hour), or a minute when it names no time, doubling while the
   answers repeat; the next good answer ends the doubling. A bot check (a
   429 carrying ``cf-mitigated: challenge``) stops the site for a day, two
   days the next time, doubling up to 30 days, and the stop survives restarts.

Shared stops (added 2026-12-16): a platform stop the scheduler keeps (Workday's
day after a bot check, kept through restarts, and its short pauses after
refusals) is shared with the gate for that platform's sites, so no reader in
the process, robots.txt included, reaches the site while it lasts. On
2026-12-16 a reader that does not ask Workday's stop itself wanted an RLI
Workday page during the stop; the gate asked that host's robots.txt first and
got a bot check. A bot check the gate sees on such a site is written into the
shared stop, not kept apart. And a request that waited its turn looks again
before it leaves: on 2026-12-16 three Workable requests already queued went
out after Workable's "wait an hour".

Content use (added 2026-12-15, Cloudflare's optional ``use`` field of the
same Content-Signal line): ACE keeps a private copy of each posting and
links back to it, which is ``use=reference``; ``use=immediate`` ("store and
reuse nothing") is therefore a refusal too.

A request robots.txt refuses never leaves: the reader gets a local 403
marked ``X-ACE-Gate: robots`` (or ``content-signal``), which the scheduler
already treats as a refusal: it backs off and closes nothing. A robots file
that cannot be reached, or a wait longer than ``MAX_WAIT_SECONDS``, gives a
local 429 with Retry-After.

Requests that are not reading someone's site pass untouched: ACE's own
hosts, this machine, and authenticated calls made for the owner (Gmail,
Google sign-in, the mail sender: they carry credentials or go to Google's
account APIs).

The gate wraps ``httpx.HTTPTransport.handle_request``, which every reader's
client ends in, so no reader can go around it. ``install()`` runs once at
the start of the scheduler and of the API. Tests that use
``httpx.MockTransport`` never touch the network and are not affected.
"""

from __future__ import annotations

import email.message
import email.utils
import io
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import urljoin, urlsplit

import httpx

logger = logging.getLogger("ace.polite")

USER_AGENT = "ACE/0.1 (personal job search; +https://ace.opik.net/bot)"

# The product token robots.txt groups are matched against (RFC 9309 2.2.1).
TOKEN = "ace"

# One request a second to one site, unless its robots.txt asks for longer.
MIN_GAP_SECONDS = 1.0

# A request that would wait longer than this for its turn is not sent now.
MAX_WAIT_SECONDS = 30.0

# A bot check (Cloudflare's "cf-mitigated: challenge") stops every request to
# that site for at least a day; it is never retried sooner.
BOT_CHECK_HOLD_SECONDS = 24 * 3600
# A site that challenges ACE again after its stop is left longer each time (a
# day, two, four ... up to 30 days); Workday keeps its owner's daily retry in
# its own shared stop. The stop and its count survive restarts when the
# process records them (``Gate.record_hold``, the scheduler's daily record).
BOT_CHECK_MAX_SECONDS = 30 * 24 * 3600

# "Too many requests" (429) or "unavailable" (503): nothing more goes to that
# site for as long as its Retry-After asks, at most an hour; a minute when it
# names no time, doubling while such answers repeat.
SLOW_DOWN_STATUSES = frozenset({429, 503})
SLOW_DOWN_SECONDS = 60.0
SLOW_DOWN_MAX_SECONDS = 3600.0

ROBOTS_FRESH_SECONDS = 24 * 3600
ROBOTS_STALE_LIMIT_SECONDS = 30 * 24 * 3600
ROBOTS_RETRY_SECONDS = 600
ROBOTS_MAX_BYTES = 500 * 1024
ROBOTS_REDIRECTS = 5
ROBOTS_TIMEOUT = {"connect": 10.0, "read": 15.0, "write": 10.0, "pool": 10.0}

# Hosts that are not someone else's site to read: ACE itself and Google's
# account and Gmail APIs, used with the owner's own grant.
EXEMPT_HOSTS = frozenset({
    "localhost", "127.0.0.1", "::1",
    "ace.opik.net",
    "gmail.googleapis.com", "www.googleapis.com", "oauth2.googleapis.com",
    "openidconnect.googleapis.com", "accounts.google.com",
})

# Credentials mean a call made for the owner with their own key, not a read.
CREDENTIAL_HEADERS = ("authorization", "x-api-key")

# Second-level labels under which a registrable domain takes three labels.
_TWO_LEVEL = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.nz", "co.jp", "co.in", "co.kr",
    "com.br", "com.mx", "com.cn", "com.sg", "com.hk", "com.tw", "co.za", "com.tr", "com.ar", "co.il",
})


def site_of(host: str) -> str:
    """The registrable domain one rate limit covers: 'fis.wd5.myworkdayjobs.com' -> 'myworkdayjobs.com'."""

    host = host.lower().rstrip(".")
    if re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host):
        return host
    labels = host.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in _TWO_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


@dataclass(frozen=True)
class Rules:
    """What one robots.txt says to ACE."""

    rules: tuple[tuple[bool, str], ...] = ()
    crawl_delay: float | None = None
    signals: tuple[tuple[str, str], ...] = ()

    def allows(self, target: str) -> bool:
        best_length, best_allowed = -1, True
        for allowed, pattern in self.rules:
            if not pattern or not _matches(pattern, target):
                continue
            if len(pattern) > best_length or (len(pattern) == best_length and allowed):
                best_length, best_allowed = len(pattern), allowed
        return best_allowed

    def signal(self, name: str) -> str | None:
        found = [value for key, value in self.signals if key == name]
        return found[-1] if found else None


NO_RULES = Rules()


def _matches(pattern: str, target: str) -> bool:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "^" + "".join(".*" if c == "*" else re.escape(c) for c in body) + ("$" if anchored else "")
    return re.match(regex, target) is not None


def _signals(value: str) -> list[tuple[str, str]]:
    found = []
    for part in value.split(","):
        key, sep, setting = part.partition("=")
        if sep:
            found.append((key.strip().lower(), setting.strip().lower()))
    return found


def parse(text: str, token: str = TOKEN) -> Rules:
    """The rules robots.txt gives ``token``: its own groups if any name it, else the '*' groups.

    Groups naming the same agent are merged (RFC 9309 2.2.1). Crawl-delay and
    Content-Signal lines belong to the group they sit in; a Content-Signal
    before any group applies to everyone.
    """

    groups: list[tuple[list[str], list[tuple[bool, str]], list[float], list[tuple[str, str]]]] = []
    agents: list[str] = []
    current = None
    in_body = False
    everyone_signals: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if in_body or current is None:
                agents = []
                current = (agents, [], [], [])
                groups.append(current)
                in_body = False
            agents.append(value.lower())
        elif key in ("allow", "disallow"):
            if current is not None:
                in_body = True
                current[1].append((key == "allow", value))
        elif key == "crawl-delay":
            if current is not None:
                in_body = True
                try:
                    current[2].append(float(value))
                except ValueError:
                    pass
        elif key == "content-signal":
            if current is None:
                everyone_signals.extend(_signals(value))
            else:
                in_body = True
                current[3].extend(_signals(value))

    def product(agent: str) -> str:
        return agent.split("/", 1)[0].strip()

    own = [g for g in groups if any(product(a) == token for a in g[0])]
    chosen = own or [g for g in groups if "*" in g[0]]
    rules = tuple(rule for g in chosen for rule in g[1])
    delays = [d for g in chosen for d in g[2] if d >= 0]
    signals = tuple(everyone_signals + [s for g in chosen for s in g[3]])
    return Rules(rules=rules, crawl_delay=max(delays) if delays else None, signals=signals)


@dataclass
class _Robots:
    rules: Rules | None  # None: nothing may be read (unreachable, no usable copy)
    fetched_at: float
    good_at: float | None
    note: str


@dataclass
class Decision:
    allowed: bool
    reason: str = ""
    kind: str = ""  # robots, content-signal, robots-unreachable
    delay: float = MIN_GAP_SECONDS


Original = Callable[[httpx.HTTPTransport, httpx.Request], httpx.Response]


@dataclass
class Gate:
    """Robots.txt, Content Signals, pace and one name for every outgoing request."""

    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    signer_factory: Callable[[], object | None] | None = None
    min_gap: float = MIN_GAP_SECONDS
    max_wait: float = MAX_WAIT_SECONDS
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _robots: dict[str, _Robots] = field(default_factory=dict)
    _host_locks: dict[str, threading.Lock] = field(default_factory=dict)
    _next: dict[str, float] = field(default_factory=dict)
    _said: dict[str, float] = field(default_factory=dict)
    _held: dict[str, float] = field(default_factory=dict)
    _slowed: dict[str, int] = field(default_factory=dict)
    _paused_until: dict[str, float] = field(default_factory=dict)
    _shared: dict[str, object] = field(default_factory=dict)
    _checks: dict[str, int] = field(default_factory=dict)
    # Where a site's stop is written down: (site, end on the wall clock, bot checks in a row). None: memory only.
    record_hold: Callable[[str, datetime, int], None] | None = None
    wall_clock: Callable[[], float] = time.time
    # The unwrapped send and a transport of its own, for robots files asked on behalf of urllib readers.
    original: Original | None = None
    _own: httpx.HTTPTransport | None = None

    # -- who passes untouched ------------------------------------------------
    @staticmethod
    def exempt(request: httpx.Request) -> bool:
        host = (request.url.host or "").lower()
        if host in EXEMPT_HOSTS or host.endswith(".localhost"):
            return True
        return any(name in request.headers for name in CREDENTIAL_HEADERS)

    # -- name and signature --------------------------------------------------
    def _identify(self, request: httpx.Request) -> None:
        request.headers["User-Agent"] = USER_AGENT
        if "signature" in request.headers:
            return
        signer = self._signer()
        if signer is not None:
            from backend.app.adapters.web_bot_auth import authority

            for name, value in signer.request_headers(authority(request.url)).items():  # type: ignore[attr-defined]
                request.headers[name] = value

    def _signer(self):
        if self.signer_factory is not None:
            return self.signer_factory()
        from backend.app.adapters.web_bot_auth import configured_signer

        return configured_signer()

    # -- pace -----------------------------------------------------------------
    def _turn(self, site: str, gap: float) -> float | None:
        """Reserve this site's next turn; how long to wait for it, or None when too long."""

        with self._lock:
            now = self.clock()
            start = max(now, self._next.get(site, now))
            wait = start - now
            if wait > self.max_wait:
                return None
            self._next[site] = start + gap
            return wait

    def _wait_turn(self, site: str, gap: float) -> bool:
        wait = self._turn(site, gap)
        if wait is None:
            return False
        if wait > 0:
            self.sleep(wait)
        return True

    # -- robots.txt -----------------------------------------------------------
    def _host_lock(self, key: str) -> threading.Lock:
        with self._lock:
            return self._host_locks.setdefault(key, threading.Lock())

    def robots(self, transport: httpx.HTTPTransport, original: Original, url: httpx.URL) -> _Robots:
        key = f"{url.scheme}://{url.netloc.decode('ascii') if isinstance(url.netloc, bytes) else url.netloc}"
        with self._host_lock(key):
            now = self.clock()
            held = self._robots.get(key)
            if held is not None:
                age = now - held.fetched_at
                if held.rules is not None and age < ROBOTS_FRESH_SECONDS:
                    return held
                if held.rules is None and age < ROBOTS_RETRY_SECONDS:
                    return held
            read = self._read_robots(transport, original, key, url.host or "")
            if read.rules is None and held is not None and held.good_at is not None \
                    and now - held.good_at < ROBOTS_STALE_LIMIT_SECONDS:
                # Unreachable now: keep following the last copy that was read (RFC 9309 2.4).
                read = _Robots(held.rules, now, held.good_at, read.note + " Following the copy read earlier.")
                # Ask again after the retry interval, not a day.
                read.fetched_at = now - ROBOTS_FRESH_SECONDS + ROBOTS_RETRY_SECONDS
            self._robots[key] = read
            return read

    def _read_robots(self, transport, original: Original, origin: str, host: str) -> _Robots:
        now = self.clock()
        url = origin + "/robots.txt"
        for _ in range(ROBOTS_REDIRECTS + 1):
            target = httpx.URL(url)
            if not self._wait_turn(site_of(target.host or host), self.min_gap):
                return _Robots(None, now, None, "Its robots file could not be asked yet (ACE's turn was too far off).")
            request = httpx.Request("GET", target, headers={"Accept": "text/plain, */*"},
                                    extensions={"timeout": dict(ROBOTS_TIMEOUT)})
            self._identify(request)
            try:
                response = original(transport, request)
            except httpx.HTTPError as exc:
                return _Robots(None, now, None, f"Its robots file did not answer ({type(exc).__name__}).")
            try:
                status = response.status_code
                self.note_answer(target.host or host, status, response.headers)
                if 300 <= status < 400 and response.headers.get("location"):
                    url = urljoin(url, response.headers["location"])
                    continue
                if 200 <= status < 300:
                    body = b""
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) >= ROBOTS_MAX_BYTES:
                            body = body[:ROBOTS_MAX_BYTES]
                            break
                    return _Robots(parse(body.decode("utf-8", "replace")), now, now, f"Robots file read ({status}).")
                if 400 <= status < 500 and status != 429:
                    return _Robots(NO_RULES, now, now, f"Robots file answered {status}: no rules.")
                return _Robots(None, now, None, f"Robots file answered {status}: nothing is read until it answers.")
            finally:
                response.close()
        return _Robots(None, now, None, "Robots file redirected too many times.")

    def decide(self, transport, original: Original, request: httpx.Request) -> Decision:
        url = request.url
        if url.path == "/robots.txt":
            return Decision(True, delay=self.min_gap)
        held = self.robots(transport, original, url)
        if held.rules is None:
            return Decision(False, held.note, "robots-unreachable")
        rules = held.rules
        target = url.raw_path.decode("ascii", "replace") or "/"
        if not rules.allows(target):
            return Decision(False, "Robots file disallows " + target.split("?", 1)[0] + ".", "robots")
        if rules.signal("search") == "no":
            return Decision(False, "Content-Signal search=no.", "content-signal")
        if rules.signal("use") == "immediate":
            return Decision(False, "Content-Signal use=immediate (ACE keeps a private copy).", "content-signal")
        delay = max(self.min_gap, rules.crawl_delay or 0.0)
        return Decision(True, delay=delay)

    # -- the wrapper ----------------------------------------------------------
    def share_hold(self, sites, hold) -> None:
        """Keep a platform's own stop for these sites (``hold.remaining()`` seconds, ``hold.stop_after_bot_check()``)."""

        with self._lock:
            for site in sites:
                self._shared[site] = hold

    def _shared_for(self, site: str) -> float:
        hold = self._shared.get(site)
        return float(hold.remaining()) if hold is not None else 0.0  # type: ignore[attr-defined]

    def _not_now(self, request: httpx.Request, site: str) -> httpx.Response | None:
        """The local answer for a site that must not be asked now, or None when it may be."""

        if self._held_for(site):
            return self._stopped(request, site)
        shared = self._shared_for(site)
        if shared:
            # Not a bot check of its own: the platform's stop (or short pause) is already kept where it lives.
            return _local(request, 429, "Platform stopped (ACE gate)", "held", {"Retry-After": str(int(shared) + 1)})
        return None

    def handle(self, transport: httpx.HTTPTransport, request: httpx.Request, original: Original) -> httpx.Response:
        if self.exempt(request):
            return original(transport, request)
        self._identify(request)
        host = request.url.host or ""
        site = site_of(host)
        stop = self._not_now(request, site)
        if stop is not None:
            return stop
        decision = self.decide(transport, original, request)
        stop = self._not_now(request, site)  # its robots.txt answered with a bot check
        if stop is not None:
            return stop
        if not decision.allowed:
            self._say(host, decision)
            if decision.kind == "robots-unreachable":
                return _local(request, 429, "Robots file unreachable (ACE gate)", decision.kind,
                              {"Retry-After": str(ROBOTS_RETRY_SECONDS)})
            return _local(request, 403, "Refused by robots.txt (ACE gate)", decision.kind)
        if not self._wait_turn(site, decision.delay):
            return _local(request, 429, "Waiting for this site's turn (ACE gate)", "pace",
                          {"Retry-After": str(int(self.max_wait))})
        # While it waited, the site may have said "slow down", a bot check or a stop may have begun.
        stop = self._not_now(request, site)
        if stop is not None:
            return stop
        paused = self._paused_for(site)
        if paused:
            return _local(request, 429, "Waiting for this site's turn (ACE gate)", "pace",
                          {"Retry-After": str(int(paused) + 1)})
        response = original(transport, request)
        self.note_answer(host, response.status_code, response.headers)
        return response

    def _paused_for(self, site: str) -> float:
        with self._lock:
            return max(0.0, self._paused_until.get(site, 0.0) - self.clock())

    def _stopped(self, request: httpx.Request, site: str) -> httpx.Response:
        # Marked as the bot check it stands for, so a reader that keeps its
        # own stop (Workday's, kept through restarts) records it too.
        return _local(request, 429, "Stopped after a bot check (ACE gate)", "bot-check",
                      {"Retry-After": str(int(self._held_for(site))), "cf-mitigated": "challenge"})

    def _held_for(self, site: str) -> float:
        """Seconds left in a site's stop after a bot check, or 0."""

        with self._lock:
            until = self._held.get(site, 0.0)
        return max(0.0, until - self.clock())

    def note_answer(self, host: str, status: int, headers) -> None:
        """What a site's answer asks of ACE: a day's stop after a bot check, a pause after 429 or 503."""

        site = site_of(host)
        if (headers.get("cf-mitigated") or "").strip().lower() == "challenge":
            shared = self._shared.get(site)
            if shared is not None:
                # Written into the platform's own stop, which a restart keeps (Workday's daily record).
                seconds = int(shared.stop_after_bot_check())  # type: ignore[attr-defined]
                checks = None
            else:
                with self._lock:
                    now = self.clock()
                    in_force = self._held.get(site, 0.0) > now
                    # An answer to a request sent before the stop began is the same refusal: not counted again.
                    checks = self._checks.get(site, 0) + (0 if in_force else 1)
                    checks = max(1, checks)
                    self._checks[site] = checks
                    seconds = min(BOT_CHECK_HOLD_SECONDS * 2 ** min(checks - 1, 16), BOT_CHECK_MAX_SECONDS)
                    self._held[site] = max(self._held.get(site, 0.0), now + seconds)
                    seconds = int(self._held[site] - now)
                self._record(site, seconds, checks)
            logger.info("polite_bot_check host=%s site=%s held_seconds=%d shared=%s checks_in_row=%s", host, site,
                        seconds, "yes" if shared is not None else "no", checks if checks is not None else "-")
            return
        if status in SLOW_DOWN_STATUSES:
            asked = self._retry_after(headers.get("retry-after"))
            with self._lock:
                repeats = self._slowed.get(site, 0)
                self._slowed[site] = repeats + 1
                pause = asked if asked is not None else SLOW_DOWN_SECONDS * (2 ** min(repeats, 6))
                pause = min(max(pause, self.min_gap), SLOW_DOWN_MAX_SECONDS)
                now = self.clock()
                self._next[site] = max(self._next.get(site, now), now + pause)
                self._paused_until[site] = max(self._paused_until.get(site, 0.0), now + pause)
            logger.info("polite_slow_down host=%s site=%s status=%d pause_seconds=%d asked=%s",
                        host, site, status, pause, "yes" if asked is not None else "no")
        elif 200 <= status < 400:
            with self._lock:
                self._slowed.pop(site, None)
                answered_after_stop = site in self._checks and self._held.get(site, 0.0) <= self.clock()
                if answered_after_stop:
                    self._checks.pop(site, None)
            if answered_after_stop:
                self._record(site, 0, 0)  # a plain answer: the next bot check is a day again

    def _record(self, site: str, seconds: float, checks: int) -> None:
        if self.record_hold is None:
            return
        try:
            self.record_hold(site, datetime.now(timezone.utc) + timedelta(seconds=seconds), checks)
        except Exception:  # The stop stands in memory even when it cannot be written down.
            logger.warning("polite_hold_not_recorded site=%s", site, exc_info=True)

    def restore_hold(self, site: str, until: datetime, checks: int, *, now: datetime | None = None) -> bool:
        """A stop read back after a restart: held until ``until`` (wall clock); its count kept either way."""

        left = (until - (now or datetime.now(timezone.utc))).total_seconds()
        with self._lock:
            if checks > 0:
                self._checks[site] = max(self._checks.get(site, 0), int(checks))
            if left <= 0:
                return False
            self._held[site] = max(self._held.get(site, 0.0), self.clock() + left)
        return True

    def _retry_after(self, value: str | None) -> float | None:
        """Retry-After as seconds from now: a number of seconds or an HTTP date (RFC 9110 10.2.3)."""

        if not value:
            return None
        value = value.strip()
        if value.isdigit():
            return float(value)
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when is None or when.tzinfo is None:
            return None
        return max(0.0, when.timestamp() - self.wall_clock())

    def _say(self, host: str, decision: Decision) -> None:
        """One log line per host and kind an hour."""

        key = host + " " + decision.kind
        now = self.clock()
        with self._lock:
            if now - self._said.get(key, -1e18) < 3600:
                return
            self._said[key] = now
        logger.info("polite_refused host=%s kind=%s reason=%s", host, decision.kind, decision.reason)


    # -- urllib readers (discovery's probes) -----------------------------------
    def check_url(self, method: str, url: str, headers: dict[str, str]) -> tuple[Decision, dict[str, str]]:
        """The same decision for a request made with urllib: the headers to send and whether it may go.

        Waits for the site's turn when it may; the caller raises the refusal.
        """

        request = httpx.Request(method, url, headers=headers)
        if self.exempt(request):
            return Decision(True), dict(request.headers)
        self._identify(request)
        site = site_of(request.url.host or "")
        if self._held_for(site) or self._shared_for(site):
            return Decision(False, "Stopped after a bot check.", "bot-check"), dict(request.headers)
        if self.original is None:
            self.original = httpx.HTTPTransport.handle_request
        if self._own is None:
            self._own = httpx.HTTPTransport()
        decision = self.decide(self._own, self.original, request)
        if not decision.allowed:
            self._say(request.url.host or "", decision)
            return decision, dict(request.headers)
        if not self._wait_turn(site, decision.delay):
            return Decision(False, "Waiting for this site's turn.", "pace"), dict(request.headers)
        if self._held_for(site) or self._shared_for(site):
            return Decision(False, "Stopped after a bot check.", "bot-check"), dict(request.headers)
        if self._paused_for(site):
            return Decision(False, "Waiting for this site's turn.", "pace"), dict(request.headers)
        return decision, dict(request.headers)


class _UrllibGate(urllib.request.BaseHandler):
    """urllib's way into the same gate: one name, robots.txt, Content Signals and pace."""

    handler_order = 100

    def __init__(self, gate: Gate) -> None:
        self._gate = gate

    def _before(self, req: urllib.request.Request) -> urllib.request.Request:
        headers = dict(req.header_items())
        decision, sent = self._gate.check_url(req.get_method(), req.full_url, headers)
        if not decision.allowed:
            status = 403 if decision.kind in ("robots", "content-signal") else 429
            phrase = "Refused by robots.txt (ACE gate)" if status == 403 else "Not now (ACE gate)"
            raise urllib.error.HTTPError(req.full_url, status, phrase,
                                         _message({"X-ACE-Gate": decision.kind}),
                                         io.BytesIO(phrase.encode("ascii")))
        for name, value in sent.items():
            if name.lower() in ("user-agent", "signature", "signature-input", "signature-agent"):
                req.add_unredirected_header(name.capitalize(), value)
                req.headers.pop(name.capitalize(), None)
        return req

    def _after(self, req: urllib.request.Request, response):
        request = httpx.Request(req.get_method(), req.full_url, headers=dict(req.header_items()))
        if not self._gate.exempt(request):
            self._gate.note_answer(request.url.host or "", response.getcode() or 0, response.headers)
        return response

    http_request = _before
    https_request = _before
    http_response = _after
    https_response = _after


def _message(values: dict[str, str]):
    message = email.message.Message()
    for name, value in values.items():
        message[name] = value
    return message


def _local(request: httpx.Request, status: int, phrase: str, kind: str, extra: dict[str, str] | None = None) -> httpx.Response:
    headers = {"X-ACE-Gate": kind, "Content-Type": "text/plain", **(extra or {})}
    return httpx.Response(status, headers=headers, content=phrase.encode("ascii"), request=request,
                          extensions={"reason_phrase": phrase.encode("ascii"), "http_version": b"HTTP/1.1"})


_installed: tuple[Original, Gate] | None = None


def install(gate: Gate | None = None) -> Gate:
    """Route every real HTTP request in this process through the gate. Idempotent."""

    global _installed
    if _installed is not None:
        return _installed[1]
    original: Original = httpx.HTTPTransport.handle_request
    chosen = gate or Gate()

    def handle_request(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        return chosen.handle(self, request, original)

    httpx.HTTPTransport.handle_request = handle_request  # type: ignore[method-assign]
    chosen.original = original
    urllib.request.install_opener(urllib.request.build_opener(_UrllibGate(chosen)))
    _installed = (original, chosen)
    logger.info("polite_gate_installed user_agent=%r min_gap=%s", USER_AGENT, chosen.min_gap)
    return chosen


def uninstall() -> None:
    """Undo ``install`` (tests)."""

    global _installed
    if _installed is not None:
        httpx.HTTPTransport.handle_request = _installed[0]  # type: ignore[method-assign]
        urllib.request.install_opener(None)
        _installed = None


def installed() -> Gate | None:
    return _installed[1] if _installed else None


__all__ = ["Gate", "Rules", "USER_AGENT", "TOKEN", "install", "installed", "parse", "site_of", "uninstall"]
