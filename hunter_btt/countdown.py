"""Monotonic per-zone runtime countdown state."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass(slots=True)
class ZoneCountdown:
    """A single zone's countdown, independent of other zones."""

    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    wall_clock: Callable[[], float] = field(default=time.time, repr=False)
    _deadline: float | None = field(default=None, init=False, repr=False)
    _wall_deadline: float | None = field(default=None, init=False, repr=False)

    def start(self, seconds: int) -> None:
        """Start or replace this countdown with a positive duration."""
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
            raise ValueError("Countdown duration must be a positive integer")
        self._deadline = self.clock() + seconds
        self._wall_deadline = self.wall_clock() + seconds

    def synchronize(self, seconds: int) -> None:
        """Correct this zone's deadline from a controller FF8A report."""
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
            raise ValueError("Countdown synchronization must be a non-negative integer")
        if seconds == 0:
            self.stop()
        else:
            self.start(seconds)

    def stop(self) -> None:
        """Clear this zone's countdown."""
        self._deadline = None
        self._wall_deadline = None

    def remaining_seconds(self) -> int:
        """Return rounded-up remaining seconds, or zero when inactive/expired."""
        if self._deadline is None:
            return 0
        remaining = self._deadline - self.clock()
        if remaining <= 0:
            self._deadline = None
            self._wall_deadline = None
            return 0
        return math.ceil(remaining)

    @property
    def deadline(self) -> float | None:
        """Return the monotonic deadline for internal scheduling/testing."""
        return self._deadline

    @property
    def deadline_timestamp(self) -> float | None:
        """Return the corresponding Unix timestamp for HA publication."""
        return self._wall_deadline
