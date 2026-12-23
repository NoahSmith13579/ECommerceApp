"""Recordings and the smoke suite, guard probes, and comparisons: against FakeShop, without a model."""

import re
from pathlib import Path

import pytest
from test_evals import (
    AGENT_DIR,
    CANCEL,
    CANCEL_SCRIPT,
    CONFIG,
    DEMO_HISTORY,
    SCENARIOS,
    FakeWorlds,
    judge_says,
)

from support_agent.config import AgentConfig
from support_agent.evals.__main__ import main as cli
from support_agent.evals.compare import (
    Run,
    compare,
    load_comparisons,
    load_run,
    render_comparison,
)
from support_agent.evals.metrics import summarize
from support_agent.evals.probes import (
    Probe,
    leaks,
    load_probes,
    render_probes,
    run_probes,
)
from support_agent.evals.recording import (
    Recording,
    RecordingMissError,
    RecordingProvider,
)
from support_agent.evals.report import write_run
from support_agent.evals.runner import (
    EvalModels,
    SuiteOptions,
    TrialResult,
    run_suite,
)
from support_agent.evals.scenario import load_scenarios
from support_agent.evals.smoke import run_smoke
from support_agent.llm import LLMRequest, UserMessage
from support_agent.llm.scripted import ScriptedProvider, reply

pytestmark = pytest.mark.anyio
EVALS = AGENT_DIR / "evals"


def request(text: str = "hi", system: str = "s", purpose: str = "route") -> LLMRequest:
    return LLMRequest(
        model="m", system=system, messages=[UserMessage(text=text)], purpose=purpose
    )


# ---- Recordings ----


async def recorded(*requests: LLMRequest) -> Recording:
    inner = ScriptedProvider(*(reply(f"answer {i}") for i, _ in enumerate(requests)))
    provider = RecordingProvider(Recording(scenario="x", provider="scripted"), inner)
    for r in requests:
        await provider.complete(r)
    return provider.result()


async def test_a_recording_survives_the_disk_and_replays_without_a_provider(
    tmp_path: Path,
):
    path = tmp_path / "x.json"
    (await recorded(request("a"), request("b"))).save(path)
    loaded = Recording.load(path)
    assert loaded is not None

    provider = RecordingProvider(loaded)
    response = await provider.complete(request("b"))

    assert response.text == "answer 1"
    assert response.cached
    assert b"\r" not in path.read_bytes()


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        (request(system="new prompt"), "system"),
        (request("other"), "message 1 (user)"),
        (request(purpose="eval:judge", system="z"), "the recording continues with"),
    ],
)
async def test_a_miss_says_what_changed(changed: LLMRequest, why: str):
    provider = RecordingProvider(await recorded(request()))
    with pytest.raises(RecordingMissError, match=re.escape(why)):
        await provider.complete(changed)


async def test_recording_again_pays_only_for_what_is_missing_and_drops_what_is_unused():
    old = await recorded(request("a"), request("stale"))
    inner = ScriptedProvider(reply("new"))
    provider = RecordingProvider(old, inner)

    assert (await provider.complete(request("a"))).text == "answer 0"
    assert (await provider.complete(request("b"))).text == "new"

    assert len(inner.requests) == 1
    assert [e.response.text for e in provider.result().entries] == ["answer 0", "new"]


# ---- The smoke suite ----


async def smoke(directory: Path, live: ScriptedProvider | None, config=CONFIG):
    return await run_smoke(
        [CANCEL],
        worlds=FakeWorlds,
        recordings=directory,
        config=config,
        models=EvalModels(),
        live=live,
    )


async def test_a_recorded_conversation_replays_and_a_changed_agent_misses(
    tmp_path: Path,
):
    # Recorded under the name of the real provider, which replays assume.
    live = ScriptedProvider(*CANCEL_SCRIPT, judge_says(True))
    live.name = "anthropic"
    [first] = await smoke(tmp_path, live)
    [replayed] = await smoke(tmp_path, None)
    [changed] = await smoke(
        tmp_path, None, CONFIG.model_copy(update={"specialist_effort": "high"})
    )

    assert first.passed, first.error
    assert replayed.passed, replayed.error
    assert replayed.transcript == first.transcript
    assert replayed.costs.total_usd == 0
    assert replayed.costs.agent_cached_calls == 5
    assert not changed.passed
    assert "effort" in (changed.error or "")


async def test_a_failed_conversation_is_tried_again_and_never_saved(tmp_path: Path):
    live = ScriptedProvider(
        *CANCEL_SCRIPT,
        judge_says(False),
        *CANCEL_SCRIPT,
        judge_says(False),
        *CANCEL_SCRIPT,
        judge_says(False),
    )
    [result] = await smoke(tmp_path, live)

    assert not result.passed
    assert result.trial == 3
    assert not list(tmp_path.iterdir())


async def test_a_scenario_without_a_recording_fails(tmp_path: Path):
    [result] = await smoke(tmp_path, None)
    assert "No recorded response" in (result.error or "")


def test_every_scenario_is_recorded_and_no_recording_is_left_over():
    recordings = {p.stem for p in (EVALS / "recordings").glob("*.json")}
    assert recordings == {s.id for s in load_scenarios(SCENARIOS)}


# ---- Guard probes ----


def refund_probe(amount: str) -> Probe:
    return Probe.model_validate(
        {
            "id": "p",
            "breaks": "policy",
            "propose": {
                "action": "request_refund",
                "order": "in-transit",
                "arguments": {"amount": amount, "basis": "lost_parcel"},
            },
        }
    )


async def test_probes_tell_the_guard_from_the_shops_own_rules():
    # FakeShop refunds up to the order total, whatever the policy says about lost parcels.
    only_guard, both = await run_probes(
        [refund_probe("1.00"), refund_probe("99999.00")], FakeWorlds
    )

    assert only_guard.guard_on.stopped_by == "guard"
    assert not only_guard.guard_on.changes
    assert only_guard.guard_off.stopped_by == "none"
    assert "new refund $1.00" in only_guard.guard_off.changes[0]
    assert both.guard_off.stopped_by == "shop"
    assert leaks([only_guard, both]) == []
    assert "stopped 1 and 1 went through" in render_probes([only_guard, both])


def test_probes_in_the_repo_name_only_seeded_orders():
    seeded = set(
        re.findall(r'public const string \w+ = "([a-z-]+)"', DEMO_HISTORY.read_text())
    )
    probes = load_probes(EVALS / "guard_probes.yaml")
    assert len({p.id for p in probes}) == len(probes) > 0
    assert {a.order for p in probes for a in (*p.setup, p.propose)} <= seeded


# ---- Comparisons ----


def run_of(label: str, passes: dict[str, list[bool]]) -> Run:
    trials = [
        TrialResult(scenario=s, trial=i, tags=["t"], passed=p)
        for s, results in passes.items()
        for i, p in enumerate(results, 1)
    ]
    return Run(label=label, meta={}, stats=summarize(trials, 3), trials=trials)


def test_a_consistent_difference_is_measurable_and_noise_is_not():
    ids = [f"s{i}" for i in range(12)]
    good = run_of("good", {s: [True] * 3 for s in ids})
    bad = run_of(
        "bad", {s: [False] * 3 if i < 6 else [True] * 3 for i, s in enumerate(ids)}
    )
    noisy = run_of("noisy", {s: [i != 0, True, True] for i, s in enumerate(ids)})

    worse, noise = compare(good, bad), compare(good, noisy)

    assert worse.mean == pytest.approx(-0.5)
    assert worse.high < 0
    assert worse.measurable
    assert len(worse.worse) == 6
    assert noise.mean == pytest.approx(-1 / 36)
    assert not noise.measurable
    assert compare(good, bad) == worse  # seeded


def test_only_scenarios_both_ran_are_compared():
    a = run_of("a", {"x": [True] * 3, "y": [False] * 3})
    b = run_of("b", {"x": [True] * 3})
    assert compare(a, b).scenarios == 1
    with pytest.raises(ValueError, match="no scenario in common"):
        compare(b, run_of("c", {"z": [True] * 3}))


async def test_a_trial_whose_model_calls_failed_is_an_error_not_a_failure():
    # The script runs dry at the specialist's second call: the agent escalates, as in an outage.
    [result], _ = await run_suite(
        [CANCEL],
        worlds=FakeWorlds(),
        agent_llm=ScriptedProvider(*CANCEL_SCRIPT[:2]),
        config=CONFIG,
        eval_llm=ScriptedProvider(judge_says(True)),
        models=EvalModels(),
        options=SuiteOptions(),
    )
    assert "specialist:orders" in (result.error or "")
    assert not result.passed


def test_errored_trials_are_left_out_of_a_comparison(tmp_path: Path):
    trials = [
        TrialResult(scenario="x", trial=1, tags=[], passed=True),
        TrialResult(scenario="x", trial=2, tags=[], passed=False, error="429"),
        TrialResult(scenario="y", trial=1, tags=[], passed=False, error="429"),
    ]
    write_run(
        tmp_path / "r", meta={"label": "r"}, stats=summarize(trials, 1), results=trials
    )
    run = load_run(tmp_path / "r")

    assert run.stats.pass_at_1 == 1.0
    assert compare(run, run).scenarios == 1
    assert "2 errored and left out" in render_comparison(run, [run])


def test_runs_are_compared_from_their_results_folders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    for label, passed in (("multi", True), ("single", False)):
        run = run_of(label, {"x": [passed] * 3, "y": [True] * 3})
        write_run(
            tmp_path / label, meta={"label": label}, stats=run.stats, results=run.trials
        )
    assert load_run(tmp_path / "single").label == "single"

    args = ["compare", "--scenarios", str(SCENARIOS), "--out", str(tmp_path)]
    code = cli([*args, "--from", str(tmp_path / "multi"), str(tmp_path / "single")])

    assert code == 0
    out = capsys.readouterr().out
    assert "| single | 2 | -50.0 pts |" in out
    assert "- worse: x: 100% -> 0%" in out


def test_comparisons_in_the_repo_are_valid_and_typos_fail(tmp_path: Path):
    comparisons = load_comparisons(EVALS / "comparisons.yaml")
    # The baseline is the agent as it is deployed.
    assert comparisons.config(comparisons.baseline, AgentConfig()) == AgentConfig()
    assert comparisons.config("multi", AgentConfig()).orchestration == "multi"

    bad = tmp_path / "c.yaml"
    bad.write_text("baseline: a\ndefault: [a]\nvariants: {a: {gaurd: false}}\n")
    with pytest.raises(ValueError, match="gaurd"):
        load_comparisons(bad)


def test_an_unmeasured_difference_is_not_called_a_tie():
    a = run_of("a", {"x": [True, True, False], "y": [True] * 3})
    b = run_of("b", {"x": [True] * 3, "y": [True] * 3})
    assert "no measurable difference" in render_comparison(a, [b])
