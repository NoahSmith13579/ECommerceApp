"""The replayed smoke suite: every scenario against the real shop, with recorded model responses.

The shop runs with a fixed clock and is wiped before each scenario (FixedWorlds), so the agent, the
simulated customer and the judge all send exactly the requests that were recorded. Replays need no
credentials and cost nothing, which makes them a pull-request gate: a change to a prompt, tool, guard
rule, policy text or shop response either leaves every request as it was, or misses the recording and has
to be recorded again (and pass) before it can merge.

A recording is one passing conversation. It says nothing about how often the agent passes: that is what
live runs with -k measure.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..config import AgentConfig
from ..llm import LLMProvider
from .recording import Recording, RecordingProvider
from .runner import EvalModels, TrialResult, run_trial
from .scenario import Scenario
from .world import WorldFactory


def recording_path(directory: Path, scenario: Scenario) -> Path:
    return directory / f"{scenario.id}.json"


async def run_smoke(
    scenarios: list[Scenario],
    *,
    # A new factory per trial: its first world starts from a wiped shop.
    worlds: Callable[[], WorldFactory],
    recordings: Path,
    config: AgentConfig,
    models: EvalModels,
    # Records what is missing through this provider; None only replays.
    live: LLMProvider | None = None,
    fresh: bool = False,
    attempts: int = 3,
    max_cost_usd: float | None = None,
    on_result: Callable[[TrialResult], None] | None = None,
) -> list[TrialResult]:
    """One result per scenario, one at a time (they share the shop's database).

    Recording starts from the existing file, so only conversations that changed are paid for (fresh
    ignores it). A failed conversation is tried again from scratch, up to attempts times, and is never
    saved.
    """
    results: list[TrialResult] = []
    spent = 0.0
    for scenario in scenarios:
        path = recording_path(recordings, scenario)
        provider_name = live.name if live else "anthropic"
        empty = Recording(scenario=scenario.id, provider=provider_name)
        existing = Recording.load(path)
        result: TrialResult | None = None
        for attempt in range(1, (attempts if live else 1) + 1):
            if live and max_cost_usd is not None and spent >= max_cost_usd:
                break
            start = empty if live and (fresh or attempt > 1) else existing or empty
            llm = RecordingProvider(start, live)
            result = await run_trial(
                scenario,
                attempt,
                worlds=worlds(),
                agent_llm=llm,
                config=config,
                eval_llm=llm,
                models=models,
            )
            spent += result.costs.total_usd
            if on_result is not None:
                on_result(result)
            if result.passed:
                if live:
                    llm.result().save(path)
                break
        results.append(
            result
            or TrialResult(
                scenario=scenario.id,
                trial=0,
                tags=scenario.tags,
                passed=False,
                error="not run: the cost cap was reached",
            )
        )
    return results
