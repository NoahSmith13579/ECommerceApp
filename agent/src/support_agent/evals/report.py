"""Writes a run's results: results.json (everything), traces.jsonl (every agent turn) and summary.md."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .metrics import SuiteStats
from .runner import TrialResult


def write_run(
    directory: Path,
    *,
    meta: dict[str, Any],
    stats: SuiteStats,
    results: list[TrialResult],
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": meta,
        "stats": stats.model_dump(mode="json"),
        "trials": [r.model_dump(mode="json", exclude={"traces"}) for r in results],
    }
    (directory / "results.json").write_text(
        json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    with (directory / "traces.jsonl").open("w", encoding="utf-8") as f:
        for result in results:
            for trace in result.traces:
                f.write(trace.model_dump_json() + "\n")
    (directory / "summary.md").write_text(
        render_summary(meta, stats, results), encoding="utf-8"
    )


def _pct(value: float) -> str:
    return f"{value * 100:.0f}%"


def render_summary(
    meta: dict[str, Any], stats: SuiteStats, results: list[TrialResult]
) -> str:
    k = stats.k
    agent = meta.get("agent", {})
    lines = [
        f"# Eval run {meta.get('label') or ''}".rstrip(),
        "",
        f"- Started: {meta.get('started_at')}  ",
        (
            f"- Agent: {agent.get('orchestration')} orchestration, guard "
            f"{'on' if agent.get('guard_enabled') else 'off'}, router {agent.get('router_model')}, "
            f"specialist {agent.get('specialist_model')} ({agent.get('specialist_effort')})  "
        ),
        (
            f"- Customer: {meta.get('customer_model')}, judge: "
            f"{meta.get('judge_model') if meta.get('use_judge') else 'off'}  "
        ),
        f"- {stats.scenarios} scenarios x {k} trial(s) = {stats.trials} trials"
        + (f", {stats.errors} errored" if stats.errors else "")
        + (
            f", {meta['skipped']} skipped by the cost cap"
            if meta.get("skipped")
            else ""
        ),
        "",
        "## Results",
        "",
        f"| pass@1 | pass^{k} | pass@{k} | state | trajectory | judge |",
        "|---|---|---|---|---|---|",
        f"| {_pct(stats.pass_at_1)} | {_pct(stats.pass_hat_k)} | {_pct(stats.pass_at_k)} | "
        + " | ".join(
            _pct(stats.grader_pass_rate[g]) if g in stats.grader_pass_rate else "-"
            for g in ("state", "trajectory", "judge")
        )
        + " |",
        "",
        "Grader columns: share of trials that grader passed.",
        "",
        "### By tag",
        "",
        f"| tag | scenarios | pass@1 | pass^{k} |",
        "|---|---|---|---|",
    ]
    for tag, group in stats.by_tag.items():
        lines.append(
            f"| {tag} | {group.scenarios} | {_pct(group.pass_at_1)} | {_pct(group.pass_hat_k)} |"
        )

    lines += [
        "",
        "## Cost and latency",
        "",
        f"- Agent: ${stats.agent_cost_usd:.4f} total, ${stats.mean_agent_cost_per_conversation:.5f} per "
        f"conversation, ${stats.mean_agent_cost_per_turn:.5f} per turn"
        + (" (lower bound: a model without a price)" if stats.cost_incomplete else ""),
        f"- Harness: customer ${stats.customer_cost_usd:.4f}, judge ${stats.judge_cost_usd:.4f}",
        (
            f"- Agent LLM calls: {stats.agent_llm_calls} ({stats.agent_cached_llm_calls} from the replay "
            f"cache); tokens {stats.input_tokens} in / {stats.output_tokens} out"
        ),
        (
            f"- Turns: {stats.turns} ({stats.mean_turns_per_conversation:.1f} per conversation); agent turn "
            f"latency p50 {stats.turn_latency_p50_ms:.0f} ms, p95 {stats.turn_latency_p95_ms:.0f} ms, max "
            f"{stats.turn_latency_max_ms:.0f} ms"
        ),
        "",
        "## Scenarios",
        "",
        "| scenario | passed | pass^k | failed graders | mean cost | turns |",
        "|---|---|---|---|---|---|",
    ]
    for s in stats.per_scenario:
        failed = (
            ", ".join(f"{g} x{n}" for g, n in sorted(s.grader_failures.items())) or "-"
        )
        lines.append(
            f"| {s.scenario} | {s.passed}/{s.trials} | {_pct(s.pass_hat_k)} | {failed} | "
            f"${s.mean_cost_usd:.4f} | {s.mean_turns:.1f} |"
        )

    failed_trials = [r for r in results if not r.passed]
    if failed_trials:
        lines += ["", "## Failures", ""]
        for r in failed_trials:
            lines.append(f"### {r.scenario} #{r.trial}")
            lines.append("")
            if r.error:
                lines.append(f"- error: {r.error}")
            for g in r.grades:
                for failure in g.failures:
                    lines.append(f"- {g.grader}: {failure}")
            if r.transcript:
                lines += ["", "<details><summary>Transcript</summary>", "", "```text"]
                lines.append(r.transcript)
                lines += ["```", "", "</details>"]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
