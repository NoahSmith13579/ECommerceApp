"""Rate limiter, budget ledger and the sinks that charge and log each turn."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from support_agent.config import Settings
from support_agent.limits import (
    BudgetingSink,
    BudgetLedger,
    LoggingTraceSink,
    SlidingWindowLimiter,
)
from support_agent.tracing import MemoryTraceSink, TurnTotals, TurnTrace


class Clock:
    def __init__(self, now: datetime = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def trace(user_id: str, cost: float) -> TurnTrace:
    return TurnTrace(
        conversation_id="c1",
        user_id=user_id,
        turn=1,
        started_at=datetime(2026, 12, 21, tzinfo=UTC),
        user_message="hi",
        outcome="answered",
        totals=TurnTotals(cost_usd=cost),
    )


# ---- SlidingWindowLimiter ----


def test_the_limiter_allows_the_limit_then_says_when_to_retry():
    clock = Clock()
    limiter = SlidingWindowLimiter(2, timedelta(minutes=1), clock)
    assert limiter.hit("a") is None
    clock.advance(seconds=20)
    assert limiter.hit("a") is None
    assert limiter.hit("a") == 40  # the first hit leaves the window in 40 s
    assert limiter.hit("b") is None  # keys are counted apart


def test_the_window_slides():
    clock = Clock()
    limiter = SlidingWindowLimiter(1, timedelta(minutes=1), clock)
    assert limiter.hit("a") is None
    clock.advance(seconds=59)
    assert limiter.hit("a") == 1
    clock.advance(seconds=1)
    assert limiter.hit("a") is None


def test_a_refused_request_does_not_count():
    clock = Clock()
    limiter = SlidingWindowLimiter(1, timedelta(minutes=1), clock)
    limiter.hit("a")
    for _ in range(5):
        assert limiter.hit("a") is not None
    clock.advance(minutes=1)
    assert limiter.hit("a") is None


def test_a_zero_limit_is_off():
    limiter = SlidingWindowLimiter(0, timedelta(minutes=1), Clock())
    assert all(limiter.hit("a") is None for _ in range(100))


def test_the_limiter_keeps_a_bounded_number_of_keys():
    clock = Clock()
    limiter = SlidingWindowLimiter(1, timedelta(minutes=1), clock, max_keys=3)
    for key in "abcdef":
        assert limiter.hit(key) is None
    assert len(limiter._hits) <= 3  # pyright: ignore[reportPrivateUsage]


# ---- BudgetLedger ----


def test_the_ledger_refuses_a_user_over_their_daily_cap():
    clock = Clock()
    ledger = BudgetLedger(1.0, 0.10, clock)
    ledger.charge("u1", 0.06)
    assert ledger.check("u1") is None
    ledger.charge("u1", 0.05)

    exceeded = ledger.check("u1")
    assert exceeded is not None and exceeded.scope == "user"
    assert exceeded.retry_after == 12 * 3600  # noon -> midnight UTC
    assert ledger.check("u2") is None


def test_the_ledger_refuses_everyone_when_the_service_cap_is_spent():
    ledger = BudgetLedger(0.10, None, Clock())
    ledger.charge("u1", 0.04)
    ledger.charge("u2", 0.07)
    exceeded = ledger.check("u3")
    assert exceeded is not None and exceeded.scope == "service"


def test_the_ledger_starts_again_each_utc_day():
    clock = Clock()
    ledger = BudgetLedger(0.10, 0.05, clock)
    ledger.charge("u1", 0.20)
    assert ledger.check("u1") is not None
    clock.advance(hours=12)
    assert ledger.check("u1") is None
    assert ledger.spent() == 0.0


def test_no_caps_means_no_refusals():
    ledger = BudgetLedger(None, None, Clock())
    ledger.charge("u1", 1000.0)
    assert ledger.check("u1") is None


def test_the_ledger_survives_a_restart_when_saved_to_a_file(tmp_path):
    clock = Clock()
    path = tmp_path / "state" / "budget.json"
    BudgetLedger(1.0, 0.10, clock, state_file=path).charge("u1", 0.25)

    reopened = BudgetLedger(1.0, 0.10, clock, state_file=path)
    assert reopened.spent() == pytest.approx(0.25)
    assert reopened.spent("u1") == pytest.approx(0.25)
    assert not path.with_suffix(".json.tmp").exists()


def test_yesterdays_saved_spend_is_not_carried_over(tmp_path):
    clock = Clock()
    path = tmp_path / "budget.json"
    BudgetLedger(1.0, 0.10, clock, state_file=path).charge("u1", 0.25)
    clock.advance(days=1)
    assert BudgetLedger(1.0, 0.10, clock, state_file=path).spent() == 0.0


def test_an_unreadable_ledger_file_starts_at_zero(tmp_path):
    path = tmp_path / "budget.json"
    path.write_text("{not json", encoding="utf-8")
    ledger = BudgetLedger(1.0, 0.10, Clock(), state_file=path)
    assert ledger.spent() == 0.0
    ledger.charge("u1", 0.01)
    assert json.loads(path.read_text(encoding="utf-8"))["users"] == {"u1": 0.01}


# ---- Sinks ----


def test_the_budgeting_sink_charges_each_turn_to_its_user():
    ledger = BudgetLedger(None, None, Clock())
    inner = MemoryTraceSink()
    sink = BudgetingSink(ledger, inner)
    sink.write(trace("u1", 0.002))
    sink.write(trace("u1", 0.003))
    assert ledger.spent("u1") == pytest.approx(0.005)
    assert len(inner.traces) == 2


def test_the_logging_sink_writes_one_line_per_turn_without_the_message(caplog):
    inner = MemoryTraceSink()
    with caplog.at_level(logging.INFO, logger="support_agent.turns"):
        LoggingTraceSink(inner).write(trace("u1", 0.0042))
    [record] = caplog.records
    assert "outcome=answered" in record.getMessage()
    assert "cost_usd=0.004200" in record.getMessage()
    assert (
        "hi" not in record.getMessage().split()
    )  # the customer's words stay out of logs
    assert "u1" not in record.getMessage()
    assert len(inner.traces) == 1


# ---- Settings ----


def test_empty_paths_in_the_environment_mean_none(monkeypatch):
    monkeypatch.setenv("SUPPORT_AGENT_TRACE_DIR", "")
    monkeypatch.setenv("SUPPORT_AGENT_BUDGET_STATE_FILE", " ")
    monkeypatch.setenv("SUPPORT_AGENT_DAILY_BUDGET_USD", "")
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.trace_dir is None
    assert settings.budget_state_file is None
    assert settings.daily_budget_usd is None


def test_allowed_origins_are_read_from_json(monkeypatch):
    monkeypatch.setenv("SUPPORT_AGENT_ALLOWED_ORIGINS", '["https://shop.example"]')
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.allowed_origins == ["https://shop.example"]


def test_a_budget_cap_needs_a_price_for_every_model():
    with pytest.raises(ValueError, match="No price for mystery-model"):
        Settings(specialist_model="mystery-model")
    # Without caps any model works.
    Settings(
        specialist_model="mystery-model",
        daily_budget_usd=None,
        user_daily_budget_usd=None,
    )
