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
import threading
import time

LOGGER = logging.getLogger("ace.scheduler.holds")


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
        self._record: Callable[[datetime], None] | None = None
        self._lasting_until: datetime | None = None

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

    def keep_lasting_with(
        self,
        record: Callable[[datetime], None] | None,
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
            self._record(until)
        except Exception:  # A hold must stand even when it cannot be written down.
            LOGGER.warning("platform_hold_not_recorded", exc_info=True)
            return False
        return True

    def held(self) -> bool:
        with self._lock:
            return self._clock() < self._until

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
