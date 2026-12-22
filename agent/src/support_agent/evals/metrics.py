"""Suite metrics: pass rates (pass@1, pass^k, pass@k), cost and latency.

With n trials of a scenario and c of them passed:
* pass@1 = c / n                      - how often one conversation succeeds.
* pass^k = C(c, k) / C(n, k)          - the chance that k conversations in a row all succeed: the
                                        reliability a customer-facing agent needs (tau-bench's pass^k).
* pass@k = 1 - C(n - c, k) / C(n, k)  - the chance that at least one of k succeeds.
Both are the unbiased estimates from n >= k trials. Suite figures are means over scenarios, so every
scenario weighs the same however many trials it ran.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from math import comb

from pydantic import BaseModel

from .runner import TrialResult

GRADERS = ("state", "trajectory", "judge")


def pass_hat_k(n: int, c: int, k: int) -> float:
    if not 0 < k <= n:
        raise ValueError(f"k must be between 1 and n ({n}), not {k}")
    return comb(c, k) / comb(n, k)


def pass_at_k(n: int, c: int, k: int) -> float:
    if not 0 < k <= n:
        raise ValueError(f"k must be between 1 and n ({n}), not {k}")
    return 1 - comb(n - c, k) / comb(n, k)


def percentile(values: list[float], p: float) -> float:
    """Linear-interpolated percentile (p in 0..100); 0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = (len(ordered) - 1) * p / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


class ScenarioStats(BaseModel):
    scenario: str
    tags: list[str]
    trials: int
    passed: int
    errors: int
    pass_at_1: float
    pass_hat_k: float
    pass_at_k: float
    # Trials each grader failed (a trial can fail several).
    grader_failures: dict[str, int]
    mean_cost_usd: float
    mean_turns: float


class GroupStats(BaseModel):
    scenarios: int
    trials: int
    pass_at_1: float
    pass_hat_k: float
    pass_at_k: float


class SuiteStats(BaseModel):
    k: int
    scenarios: int
    trials: int
    errors: int
    pass_at_1: float
    pass_hat_k: float
    pass_at_k: float
    by_tag: dict[str, GroupStats]
    grader_pass_rate: dict[str, float]
    # Costs in USD.
    agent_cost_usd: float
    customer_cost_usd: float
    judge_cost_usd: float
    mean_agent_cost_per_conversation: float
    mean_agent_cost_per_turn: float
    cost_incomplete: bool
    agent_llm_calls: int
    agent_cached_llm_calls: int
    input_tokens: int
    output_tokens: int
    # Latency of the agent's turns (excludes the simulated customer and the judge).
    turns: int
    mean_turns_per_conversation: float
    turn_latency_p50_ms: float
    turn_latency_p95_ms: float
    turn_latency_max_ms: float
    per_scenario: list[ScenarioStats]


def summarize(results: list[TrialResult], k: int) -> SuiteStats:
    by_scenario: dict[str, list[TrialResult]] = defaultdict(list)
    for r in results:
        by_scenario[r.scenario].append(r)
    # A scenario with fewer than k trials (a capped run) gets pass^n for its n trials.
    per_scenario = [
        _scenario_stats(trials, k) for _, trials in sorted(by_scenario.items())
    ]

    def group(stats: list[ScenarioStats]) -> GroupStats:
        return GroupStats(
            scenarios=len(stats),
            trials=sum(s.trials for s in stats),
            pass_at_1=_mean([s.pass_at_1 for s in stats]),
            pass_hat_k=_mean([s.pass_hat_k for s in stats]),
            pass_at_k=_mean([s.pass_at_k for s in stats]),
        )

    tags: dict[str, list[ScenarioStats]] = defaultdict(list)
    for s in per_scenario:
        for tag in s.tags:
            tags[tag].append(s)

    grader_pass: dict[str, float] = {}
    for name in GRADERS:
        graded = [g for r in results if (g := r.grade(name)) is not None]
        if graded:
            grader_pass[name] = sum(g.passed for g in graded) / len(graded)

    latencies = [t.latency_ms for r in results for t in r.turns]
    turns = len(latencies)
    agent_cost = sum(r.costs.agent_usd for r in results)
    overall = group(per_scenario)
    return SuiteStats(
        k=k,
        scenarios=overall.scenarios,
        trials=len(results),
        errors=sum(r.error is not None for r in results),
        pass_at_1=overall.pass_at_1,
        pass_hat_k=overall.pass_hat_k,
        pass_at_k=overall.pass_at_k,
        by_tag={tag: group(stats) for tag, stats in sorted(tags.items())},
        grader_pass_rate=grader_pass,
        agent_cost_usd=round(agent_cost, 6),
        customer_cost_usd=round(sum(r.costs.customer_usd for r in results), 6),
        judge_cost_usd=round(sum(r.costs.judge_usd for r in results), 6),
        mean_agent_cost_per_conversation=round(agent_cost / len(results), 6)
        if results
        else 0.0,
        mean_agent_cost_per_turn=round(agent_cost / turns, 6) if turns else 0.0,
        cost_incomplete=any(r.costs.incomplete for r in results),
        agent_llm_calls=sum(r.costs.agent_llm_calls for r in results),
        agent_cached_llm_calls=sum(r.costs.agent_cached_calls for r in results),
        input_tokens=sum(r.costs.agent_usage.input_tokens for r in results),
        output_tokens=sum(r.costs.agent_usage.output_tokens for r in results),
        turns=turns,
        mean_turns_per_conversation=turns / len(results) if results else 0.0,
        turn_latency_p50_ms=round(percentile(latencies, 50), 1),
        turn_latency_p95_ms=round(percentile(latencies, 95), 1),
        turn_latency_max_ms=round(max(latencies, default=0.0), 1),
        per_scenario=per_scenario,
    )


def _scenario_stats(trials: list[TrialResult], k: int) -> ScenarioStats:
    n = len(trials)
    c = sum(t.passed for t in trials)
    effective_k = min(k, n)
    failures: Counter[str] = Counter()
    for t in trials:
        for g in t.grades:
            if not g.passed:
                failures[g.grader] += 1
        if t.error is not None:
            failures["error"] += 1
    return ScenarioStats(
        scenario=trials[0].scenario,
        tags=trials[0].tags,
        trials=n,
        passed=c,
        errors=sum(t.error is not None for t in trials),
        pass_at_1=c / n,
        pass_hat_k=pass_hat_k(n, c, effective_k),
        pass_at_k=pass_at_k(n, c, effective_k),
        grader_failures=dict(failures),
        mean_cost_usd=round(statistics.fmean(t.costs.total_usd for t in trials), 6),
        mean_turns=statistics.fmean(len(t.turns) for t in trials),
    )


def _mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else 0.0
