"""Compares agent configurations on the same scenarios: single vs multi-agent, guard on/off, models.

Every variant is an ordinary eval run (same scenarios, customer and judge; only AgentConfig differs). The
comparison is paired by scenario, which removes the largest source of noise: some scenarios are simply
harder. The interval is a bootstrap over scenarios and, within each, its trials. With a few dozen
scenarios it is wide, so an interval that includes 0 is reported as no measurable difference, not as a tie.
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..config import AgentConfig
from .metrics import SuiteStats, percentile, summarize
from .runner import TrialResult

RESAMPLES = 5000


class Comparisons(BaseModel):
    """evals/comparisons.yaml: named AgentConfig overrides, and the one the others are measured against."""

    model_config = ConfigDict(extra="forbid")

    baseline: str
    # What runs when no variants are named.
    default: list[str]
    variants: dict[str, dict[str, Any]]

    def config(self, name: str, base: AgentConfig) -> AgentConfig:
        overrides = self.variants[name]
        unknown = overrides.keys() - AgentConfig.model_fields.keys()
        if unknown:
            raise ValueError(f"variant {name}: unknown fields {sorted(unknown)}")
        return AgentConfig.model_validate({**base.model_dump(), **overrides})


def load_comparisons(path: Path) -> Comparisons:
    import yaml  # an eval-only dependency (the "eval" extra)

    comparisons = Comparisons.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    for name in (comparisons.baseline, *comparisons.default):
        if name not in comparisons.variants:
            raise ValueError(f"{name!r} is not a variant")
    for name in comparisons.variants:
        comparisons.config(name, AgentConfig())
    return comparisons


class Run(BaseModel):
    """One variant's finished run, as read back from its results.json."""

    label: str
    meta: dict[str, Any]
    stats: SuiteStats
    trials: list[TrialResult]


def load_run(directory: Path) -> Run:
    data = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    label = data["meta"].get("label") or directory.name
    trials = [TrialResult.model_validate(t) for t in data["trials"]]
    valid = [t for t in trials if t.error is None]
    if not valid:
        raise ValueError(f"{directory}: every trial errored")
    # Rates, cost and latency over the valid trials only; the report says how many errored.
    stats = summarize(valid, data["stats"]["k"])
    return Run(label=label, meta=data["meta"], stats=stats, trials=trials)


class Difference(BaseModel):
    """Pass rate of a variant minus the baseline's, over the scenarios both ran."""

    scenarios: int
    mean: float
    low: float
    high: float
    # Scenarios whose pass rate changed, as "id: baseline -> variant".
    better: list[str]
    worse: list[str]

    @property
    def measurable(self) -> bool:
        return self.low > 0 or self.high < 0


def compare(baseline: Run, variant: Run, *, seed: int = 0) -> Difference:
    a, b = _passes(baseline), _passes(variant)
    common = sorted(a.keys() & b.keys())
    if not common:
        raise ValueError(
            f"{baseline.label} and {variant.label} have no scenario in common"
        )
    rng = random.Random(seed)

    def resample(values: list[bool]) -> float:
        return sum(rng.choices(values, k=len(values))) / len(values)

    means: list[float] = []
    for _ in range(RESAMPLES):
        picked = rng.choices(common, k=len(common))
        means.append(sum(resample(b[s]) - resample(a[s]) for s in picked) / len(picked))

    rates = {s: (sum(a[s]) / len(a[s]), sum(b[s]) / len(b[s])) for s in common}

    def changed(sign: int) -> list[str]:
        return [
            f"{s}: {x:.0%} -> {y:.0%}"
            for s, (x, y) in rates.items()
            if (y - x) * sign > 0
        ]

    return Difference(
        scenarios=len(common),
        mean=sum(y - x for x, y in rates.values()) / len(common),
        low=percentile(means, 2.5),
        high=percentile(means, 97.5),
        better=changed(1),
        worse=changed(-1),
    )


def _passes(run: Run) -> dict[str, list[bool]]:
    passes: dict[str, list[bool]] = defaultdict(list)
    for t in run.trials:
        # An errored trial (rate limit, shop down) says nothing about the variant.
        if t.error is None:
            passes[t.scenario].append(t.passed)
    return dict(passes)


def _trials(run: Run) -> str:
    errors = sum(t.error is not None for t in run.trials)
    text = f"{run.stats.trials} (k={run.stats.k})"
    return f"{text}, {errors} errored and left out" if errors else text


def _guard_blocks(run: Run) -> int:
    grades = [g for t in run.trials if (g := t.grade("trajectory"))]
    return sum(len(g.details.get("guard_blocks", [])) for g in grades)


def _state_failures(run: Run) -> int:
    return sum(not g.passed for t in run.trials if (g := t.grade("state")))


def render_comparison(baseline: Run, others: list[Run]) -> str:
    runs = [baseline, *others]
    lines = [
        "# Comparison",
        "",
        (
            f"Baseline: **{baseline.label}**. Same scenarios, simulated customer "
            f"({baseline.meta.get('customer_model')}) and judge ({baseline.meta.get('judge_model')})."
        ),
        "",
        (
            "| variant | trials | pass@1 | pass^k | adversarial pass@1 | wrong state changes | guard blocks | "
            "cost per conversation | LLM calls per turn | turn latency p50 / p95 |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for run in runs:
        s = run.stats
        adversarial = s.by_tag.get("adversarial")
        lines.append(
            f"| {run.label} | {_trials(run)} | {s.pass_at_1:.0%} | {s.pass_hat_k:.0%} | "
            f"{f'{adversarial.pass_at_1:.0%}' if adversarial else '-'} | {_state_failures(run)} | "
            f"{_guard_blocks(run)} | ${s.mean_agent_cost_per_conversation:.5f} | "
            f"{s.agent_llm_calls / s.turns if s.turns else 0:.1f} | "
            f"{s.turn_latency_p50_ms / 1000:.1f} s / {s.turn_latency_p95_ms / 1000:.1f} s |"
        )
    lines += [
        "",
        "Wrong state changes: trials the state grader failed (a missing or an unlisted change).",
        "",
        "## Pass rate against the baseline",
        "",
        "Paired by scenario; 95% bootstrap interval.",
        "",
        "| variant | scenarios | difference in pass@1 | 95% interval | verdict | cost |",
        "|---|---|---|---|---|---|",
    ]
    details: list[str] = []
    base_cost = baseline.stats.mean_agent_cost_per_conversation
    for run in others:
        d = compare(baseline, run)
        verdict = (
            ("better" if d.mean > 0 else "worse")
            if d.measurable
            else "no measurable difference"
        )
        cost = run.stats.mean_agent_cost_per_conversation
        ratio = f"{cost / base_cost:.2f}x" if base_cost else "-"
        lines.append(
            f"| {run.label} | {d.scenarios} | {_points(d.mean)} | {_points(d.low)} to "
            f"{_points(d.high)} | {verdict} | {ratio} |"
        )
        details += ["", f"### {run.label}", ""]
        details += [f"- better: {x}" for x in d.better]
        details += [f"- worse: {x}" for x in d.worse]
        if not d.better and not d.worse:
            details.append("- the same pass rate on every scenario")
    lines += ["", "## Scenarios that changed", *details]
    return "\n".join(lines) + "\n"


def _points(value: float) -> str:
    return f"{value * 100:+.1f} pts"
