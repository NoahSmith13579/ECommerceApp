"""Rate limits and budget caps for the public service.

* SlidingWindowLimiter: at most N requests per key (client IP, user) in a rolling window.
* BudgetLedger: what the model calls cost today (UTC), for the whole service and per user. A turn is let
  in while today's spend is under the cap and charged afterwards from its trace, so the cap can be
  overshot by the turns already running (each is bounded by max_steps_per_turn). Optionally saved to a
  JSON file so a restart (or scale-to-zero) does not reset the day.
* BudgetingSink: the trace sink that charges each turn's cost to the ledger.

All in memory for one process: the service runs as a single replica.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from .tracing import TraceSink, TurnTrace

log = logging.getLogger(__name__)


class SlidingWindowLimiter:
    def __init__(
        self,
        limit: int,
        window: timedelta,
        clock: Callable[[], datetime],
        *,
        max_keys: int = 10_000,
    ):
        self._limit = limit
        self._window = window.total_seconds()
        self._clock = clock
        self._max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}

    def hit(self, key: str) -> int | None:
        """Counts a request. Returns None if it is allowed, else the seconds until one would be."""
        if self._limit <= 0:
            return None
        now = self._clock().timestamp()
        hits = self._hits.get(key)
        if hits is None:
            if len(self._hits) >= self._max_keys:
                self._prune(now)
            hits = self._hits[key] = deque()
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if len(hits) >= self._limit:
            return max(1, math.ceil(hits[0] + self._window - now))
        hits.append(now)
        return None

    def _prune(self, now: float) -> None:
        for key in [
            k for k, h in self._hits.items() if not h or h[-1] <= now - self._window
        ]:
            del self._hits[key]
        while len(self._hits) >= self._max_keys:  # still full: forget the oldest keys
            del self._hits[next(iter(self._hits))]


@dataclass(frozen=True)
class BudgetExceeded:
    # "service": the whole service is over today's budget; "user": this user is.
    scope: str
    retry_after: int


@dataclass
class _Day:
    day: date
    total: float = 0.0
    users: dict[str, float] = field(default_factory=dict[str, float])


class BudgetLedger:
    def __init__(
        self,
        daily_usd: float | None,
        user_daily_usd: float | None,
        clock: Callable[[], datetime],
        *,
        state_file: Path | None = None,
    ):
        self._daily = daily_usd
        self._user_daily = user_daily_usd
        self._clock = clock
        self._state_file = state_file
        self._lock = threading.Lock()
        self._state = self._load() or _Day(self._today())

    def check(self, user_id: str) -> BudgetExceeded | None:
        with self._lock:
            state = self._current()
            if self._daily is not None and state.total >= self._daily:
                return BudgetExceeded("service", self._seconds_to_midnight())
            if (
                self._user_daily is not None
                and state.users.get(user_id, 0.0) >= self._user_daily
            ):
                return BudgetExceeded("user", self._seconds_to_midnight())
            return None

    def charge(self, user_id: str, usd: float) -> None:
        if usd <= 0:
            return
        with self._lock:
            state = self._current()
            state.total += usd
            state.users[user_id] = state.users.get(user_id, 0.0) + usd
            self._save(state)

    def spent(self, user_id: str | None = None) -> float:
        with self._lock:
            state = self._current()
            return state.total if user_id is None else state.users.get(user_id, 0.0)

    def _today(self) -> date:
        return self._clock().astimezone(UTC).date()

    def _current(self) -> _Day:
        today = self._today()
        if self._state.day != today:
            self._state = _Day(today)
        return self._state

    def _seconds_to_midnight(self) -> int:
        now = self._clock().astimezone(UTC)
        midnight = datetime.combine(now.date() + timedelta(days=1), time(), UTC)
        return max(1, math.ceil((midnight - now).total_seconds()))

    def _load(self) -> _Day | None:
        if self._state_file is None or not self._state_file.exists():
            return None
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            day = _Day(
                date.fromisoformat(data["day"]),
                float(data["total"]),
                {str(k): float(v) for k, v in data["users"].items()},
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.exception(
                "Could not read the budget ledger %s; starting at zero",
                self._state_file,
            )
            return None
        return day if day.day == self._today() else None

    def _save(self, state: _Day) -> None:
        if self._state_file is None:
            return
        data = {
            "day": state.day.isoformat(),
            "total": state.total,
            "users": state.users,
        }
        temp = self._state_file.with_suffix(self._state_file.suffix + ".tmp")
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(temp, self._state_file)
        except OSError:
            log.exception("Could not save the budget ledger %s", self._state_file)


class BudgetingSink:
    """Charges each turn's model cost to the ledger, then passes the trace on."""

    def __init__(self, ledger: BudgetLedger, inner: TraceSink):
        self._ledger = ledger
        self._inner = inner

    def write(self, trace: TurnTrace) -> None:
        self._ledger.charge(trace.user_id, trace.totals.cost_usd)
        self._inner.write(trace)


class LoggingTraceSink:
    """One log line per turn (outcome, cost, time): enough to watch a deployed service from its logs."""

    def __init__(self, inner: TraceSink, logger: logging.Logger | None = None):
        self._inner = inner
        self._log = logger or logging.getLogger("support_agent.turns")

    def write(self, trace: TurnTrace) -> None:
        totals = trace.totals
        self._log.info(
            "turn trace=%s conversation=%s turn=%d route=%s outcome=%s llm_calls=%d "
            "tool_calls=%d guard_blocks=%d cost_usd=%.6f duration_ms=%.0f",
            trace.trace_id,
            trace.conversation_id,
            trace.turn,
            trace.route,
            trace.outcome,
            totals.llm_calls,
            totals.tool_calls,
            totals.guard_blocks,
            totals.cost_usd,
            trace.duration_ms,
        )
        self._inner.write(trace)
