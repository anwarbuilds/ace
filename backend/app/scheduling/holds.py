"""A platform's pause, seen by every reader in the scheduler's process.

The scheduler pauses all of Workday after a few refusals close together
(``runtime.LANE_PAUSES``). Until 2026-11-18 only the scheduler's own turns
knew of it: the feed-link sweep and the lead check kept reading Workday
boards through the pause (GIRO's board was asked at 17:31Z and 18:01Z, inside
an 80-minute pause), and the employer-page check kept reading Workday posting
pages. Each now asks here first, and a read the pause holds back is put off,
not counted against the board.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import math
import threading
import time

LOGGER = logging.getLogger("ace.scheduler.holds")

# A bot check stops the platform for a day, and ACE asks again after each
# day however many checks came in a row (owner, 2026-12-07: "keep asking
# Workday ... our running priority until it is solved"). From 2026-12-04 to
# 2026-12-07 each check in a row doubled the stop up to a week; the count is
# still kept and logged. Never sooner than a day: a bot check is never retried.
BOT_CHECK_FIRST_SECONDS = 24 * 60 * 60
BOT_CHECK_CAP_SECONDS = 24 * 60 * 60


def bot_check_stop_seconds(checks_in_row: int) -> int:
    """The stop after the n-th bot check in a row: a day, every time."""

    n = max(1, int(checks_in_row))
    return min(BOT_CHECK_FIRST_SECONDS * 2 ** min(n - 1, 16), BOT_CHECK_CAP_SECONDS)


class PlatformHeld(RuntimeError):
    """A read was not made because its platform is paused after refusals."""


class PlatformHold:
    """When a platform's pause ends, on this process's own clock."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0.0
        # A lasting hold (a bot check's day) is written down where a restart
        # finds it (the scheduler: the database); before 2026-12-02 every
        # release restart lifted it within minutes of a challenge.
        self._record: Callable[[datetime, int], None] | None = None
        self._lasting_until: datetime | None = None
        # Bot checks in a row with no plain answer between them, kept with
        # the stop where a restart finds it.
        self._checks_in_row = 0

    def hold(
        self,
        seconds: float,
    ) -> None:
        """Hold the platform for this long from now (never shortening a hold)."""

        with self._lock:
            self._until = max(
                self._until,
                self._clock() + max(0.0, float(seconds)),
            )

    def release(self) -> None:
        with self._lock:
            self._until = 0.0
            self._lasting_until = None

    def checks_in_row(self) -> int:
        with self._lock:
            return self._checks_in_row

    def resume_checks_in_row(self, count: int) -> None:
        """The count of bot checks in a row read back at start."""

        with self._lock:
            self._checks_in_row = max(0, int(count))

    def stop_after_bot_check(self, *, now: datetime | None = None) -> int:
        """Count a bot check, hold for its doubled stop and write it down; return the seconds.

        A bot check answering a request sent before the stop began (several
        go out at once) is the same refusal: it neither counts again nor
        lengthens the stop.
        """

        with self._lock:
            in_force = self._lasting_until is not None and self._clock() < self._until
            if not in_force:
                self._checks_in_row += 1
            count = max(1, self._checks_in_row)
        seconds = bot_check_stop_seconds(count)
        if in_force:
            return seconds
        self.hold_lasting(seconds, now=now)
        return seconds

    def answered(self) -> None:
        """A plain answer from the platform: the next bot check stops it for a day again.

        Only an answer to a request sent outside a stop counts: requests
        already sent when a bot check arrives answer after it (2026-12-03 and
        12-04, about ten seconds later), and must not undo the count.
        """

        with self._lock:
            if self._checks_in_row == 0 or self._clock() < self._until:
                return
            self._checks_in_row = 0
            record = self._record
            until = self._lasting_until
        LOGGER.info("platform_answered_again checks_in_row_reset=1")
        if record is None:
            return
        try:
            record(until or datetime.now(timezone.utc), 0)
        except Exception:  # The count resets in memory either way.
            LOGGER.warning("platform_hold_not_recorded", exc_info=True)

    def keep_lasting_with(
        self,
        record: Callable[[datetime, int], None] | None,
    ) -> None:
        """Where a lasting hold's end is written down, so a restart keeps it."""

        self._record = record

    def hold_lasting(
        self,
        seconds: float,
        *,
        now: datetime | None = None,
        record: bool = True,
    ) -> datetime:
        """Hold for this long and write the end down; a failed write is logged, the hold stands."""

        self.hold(seconds)
        until = (now or datetime.now(timezone.utc)) + timedelta(seconds=max(0.0, float(seconds)))
        with self._lock:
            if self._lasting_until is None or until > self._lasting_until:
                self._lasting_until = until
            until = self._lasting_until
        if record:
            self.record_lasting()
        return until

    def lasting_until(self) -> datetime | None:
        """The end of the lasting hold still in force, on the wall clock."""

        with self._lock:
            return self._lasting_until if self._clock() < self._until else None

    def record_lasting(self) -> bool:
        """Write the lasting hold still in force down again (the maintenance repeats it)."""

        until = self.lasting_until()
        if until is None or self._record is None:
            return False
        try:
            self._record(until, self.checks_in_row())
        except Exception:  # A hold must stand even when it cannot be written down.
            LOGGER.warning("platform_hold_not_recorded", exc_info=True)
            return False
        return True

    def held(self) -> bool:
        with self._lock:
            return self._clock() < self._until

    def remaining(self) -> float:
        """Seconds until the hold ends, on this process's own clock; 0 when not held."""

        with self._lock:
            return max(0.0, self._until - self._clock())

    def free_for(self) -> float:
        """Seconds since the last hold ended: 0 while held, infinite if never held here."""

        with self._lock:
            if self._until <= 0.0:
                return math.inf
            return max(0.0, self._clock() - self._until)

    def check(
        self,
        platform: str,
    ) -> None:
        """Raise ``PlatformHeld`` while the platform is paused."""

        if self.held():
            raise PlatformHeld(
                f"{platform} is paused after refusals; this read waits for the pause to end"
            )


# The process's holds, by platform. The scheduler sets them (runtime, given
# ``holds``); tests build their own runtime without them.
HOLDS: dict[str, PlatformHold] = {
    "workday": PlatformHold(),
}
