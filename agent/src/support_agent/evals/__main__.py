"""Command line for the eval harness.

    python -m support_agent.evals list
    python -m support_agent.evals run [-k 3] [--only cancel-] [--tags adversarial] [--set guard_enabled=false]
    python -m support_agent.evals compare [--variants multi no-guard]    # against the baseline in comparisons.yaml
    python -m support_agent.evals smoke [--record]                       # recorded conversations, replayed
    python -m support_agent.evals probes                                 # what only the policy guard stops

run and compare need a shop started with the eval endpoint on (see docs/evals.md) and model credentials.
The agent reads its usual SUPPORT_AGENT_* settings (models, effort, cache mode); --set overrides any
AgentConfig field for this run. smoke and probes need the shop's eval-fixed profile and no credentials
(except smoke --record). Results go to evals/results/<time>-<label>/.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from ..app import build_llm
from ..config import AgentConfig, Settings
from .compare import Run, load_comparisons, load_run, render_comparison
from .metrics import SuiteStats, summarize
from .probes import leaks, load_probes, render_probes, run_probes
from .report import write_run
from .runner import EvalModels, SuiteOptions, TrialResult, run_suite
from .scenario import Scenario, load_scenarios, select
from .smoke import run_smoke
from .world import FixedWorlds, LiveWorlds

DEFAULT_SCENARIOS = Path("evals/scenarios")
DEFAULT_RESULTS = Path("evals/results")
DEFAULT_COMPARISONS = Path("evals/comparisons.yaml")
DEFAULT_RECORDINGS = Path("evals/recordings")
DEFAULT_PROBES = Path("evals/guard_probes.yaml")
LIVE_SHOP = "http://localhost:5099"
# The shop's eval-fixed profile: a fixed clock and a database that is wiped for every trial.
FIXED_SHOP = "http://localhost:5098"


def _overrides(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or key not in AgentConfig.model_fields:
            raise SystemExit(
                f"--set wants field=value with an AgentConfig field, not {pair!r}"
            )
        out[key] = value
    return out


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m support_agent.evals")
    sub = parser.add_subparsers(dest="command", required=True)

    def scenario_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--scenarios", type=Path, default=DEFAULT_SCENARIOS)
        p.add_argument("--only", nargs="*", help="scenario ids (or id prefixes)")
        p.add_argument("--tags", nargs="*", help="run scenarios with any of these tags")

    def shop_args(p: argparse.ArgumentParser, default_url: str) -> None:
        p.add_argument(
            "--shop-url", default=os.environ.get("EVAL_SHOP_URL", default_url)
        )
        p.add_argument("--eval-key", default=os.environ.get("EVAL_KEY", "local-eval"))
        p.add_argument("--out", type=Path, default=DEFAULT_RESULTS)

    def live_args(p: argparse.ArgumentParser, trials: int, max_cost: float) -> None:
        p.add_argument(
            "-k",
            "--trials",
            type=int,
            default=trials,
            help="trials per scenario (pass^k)",
        )
        p.add_argument("--concurrency", type=int, default=4)
        p.add_argument("--customer-model", default="claude-haiku-5-5")
        p.add_argument("--judge-model", default="claude-haiku-5-5")
        p.add_argument(
            "--no-judge",
            action="store_true",
            help="skip the LLM judge (deterministic graders only)",
        )
        p.add_argument(
            "--max-cost",
            type=float,
            default=max_cost,
            help="stop starting trials after this many USD (0: no cap)",
        )
        shop_args(p, LIVE_SHOP)

    scenario_args(sub.add_parser("list", help="list the scenarios"))

    run = sub.add_parser("run", help="run scenarios against a live shop")
    scenario_args(run)
    live_args(run, trials=1, max_cost=1.0)
    run.add_argument(
        "--label", default="", help="a name for this run (in the results folder name)"
    )
    run.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        metavar="FIELD=VALUE",
        help="override an AgentConfig field, e.g. orchestration=single",
    )
    run.add_argument(
        "--fail-under",
        type=float,
        default=None,
        help="exit 1 when pass@1 is below this fraction",
    )

    comp = sub.add_parser(
        "compare", help="run several agent variants and compare them with a baseline"
    )
    scenario_args(comp)
    live_args(comp, trials=3, max_cost=1.0)
    comp.add_argument("--comparisons", type=Path, default=DEFAULT_COMPARISONS)
    comp.add_argument("--variants", nargs="*", help="names from the comparisons file")
    comp.add_argument(
        "--from",
        dest="from_runs",
        type=Path,
        nargs="*",
        metavar="DIR",
        help="compare finished runs (results folders, baseline first) without running anything",
    )

    smoke = sub.add_parser(
        "smoke", help="replay the recorded conversations (free, no credentials)"
    )
    scenario_args(smoke)
    shop_args(smoke, FIXED_SHOP)
    smoke.add_argument("--recordings", type=Path, default=DEFAULT_RECORDINGS)
    smoke.add_argument(
        "--record",
        action="store_true",
        help="call the model for what is not recorded, and save the conversations that pass",
    )
    smoke.add_argument(
        "--fresh",
        action="store_true",
        help="with --record: ignore the existing recordings",
    )
    smoke.add_argument(
        "--max-cost", type=float, default=0.5, help="USD cap when recording"
    )

    probes = sub.add_parser(
        "probes",
        help="propose policy-breaking actions with the guard on and off (free)",
    )
    shop_args(probes, FIXED_SHOP)
    probes.add_argument("--probes", type=Path, default=DEFAULT_PROBES)
    return parser


def _progress(result: TrialResult) -> None:
    mark = "ERROR" if result.error else ("pass" if result.passed else "FAIL")
    failed = [g.grader for g in result.grades if not g.passed]
    extra = (
        f" ({', '.join(failed)})"
        if failed
        else (f" {result.error}" if result.error else "")
    )
    print(
        f"  {mark:<5} {result.scenario} #{result.trial}{extra}  "
        f"[{len(result.turns)} turns, ${result.costs.total_usd:.4f}]",
        flush=True,
    )


def _results_dir(out: Path, started: datetime, label: str) -> Path:
    return out / (started.strftime("%Y%m%d-%H%M%S") + (f"-{label}" if label else ""))


def _agent_config(settings: Settings) -> AgentConfig:
    fields = settings.model_dump(include=set(AgentConfig.model_fields))
    return AgentConfig.model_validate(fields)


def _run_live(
    args: argparse.Namespace,
    scenarios: list[Scenario],
    settings: Settings,
    config: AgentConfig,
    label: str,
    max_cost: float | None,
) -> tuple[Path, SuiteStats] | None:
    """One eval run against the live shop, written to its results folder."""
    llm = build_llm(settings)
    models = EvalModels(
        args.customer_model, args.judge_model, use_judge=not args.no_judge
    )
    options = SuiteOptions(
        trials=args.trials, concurrency=args.concurrency, max_cost_usd=max_cost
    )
    started = datetime.now(UTC)
    print(
        f"Running {len(scenarios)} scenarios x {args.trials} against {args.shop_url} "
        f"({config.orchestration}, guard {'on' if config.guard_enabled else 'off'}, "
        f"{config.specialist_model}; cache {settings.llm_cache_mode})"
    )
    results, skipped = asyncio.run(
        run_suite(
            scenarios,
            worlds=LiveWorlds(args.shop_url, args.eval_key, retry=settings.retry),
            agent_llm=llm,
            config=config,
            eval_llm=llm,
            models=models,
            options=options,
            on_result=_progress,
        )
    )
    if not results:
        print("No trial ran.", file=sys.stderr)
        return None
    stats = summarize(results, args.trials)
    directory = _results_dir(args.out, started, label)
    meta = {
        "label": label,
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "shop_url": args.shop_url,
        "agent": config.model_dump(mode="json"),
        "llm_cache_mode": str(settings.llm_cache_mode),
        "customer_model": models.customer_model,
        "judge_model": models.judge_model,
        "use_judge": models.use_judge,
        "trials_per_scenario": args.trials,
        "scenarios": [s.id for s in scenarios],
        "skipped": skipped,
    }
    write_run(directory, meta=meta, stats=stats, results=results)

    k = args.trials
    print(
        f"\npass@1 {stats.pass_at_1:.0%}  pass^{k} {stats.pass_hat_k:.0%}  pass@{k} {stats.pass_at_k:.0%}"
        f"  | errors {stats.errors}  skipped {skipped}"
    )
    print(
        f"cost: agent ${stats.agent_cost_usd:.4f}, customer ${stats.customer_cost_usd:.4f}, "
        f"judge ${stats.judge_cost_usd:.4f}  | turn latency p50 {stats.turn_latency_p50_ms:.0f} ms, "
        f"p95 {stats.turn_latency_p95_ms:.0f} ms"
    )
    print(f"Results: {directory}")
    return directory, stats


def _run(args: argparse.Namespace, scenarios: list[Scenario]) -> int:
    settings = Settings()
    config = AgentConfig.model_validate(
        {**_agent_config(settings).model_dump(), **_overrides(args.overrides)}
    )
    label = args.label.strip().replace(" ", "-")
    done = _run_live(args, scenarios, settings, config, label, args.max_cost or None)
    if done is None:
        return 2
    _, stats = done
    if args.fail_under is not None and stats.pass_at_1 < args.fail_under:
        return 1
    return 0


def _compare(args: argparse.Namespace, scenarios: list[Scenario]) -> int:
    if args.from_runs:
        runs = [load_run(d) for d in args.from_runs]
    else:
        comparisons = load_comparisons(args.comparisons)
        names: list[str] = args.variants or comparisons.default
        unknown = [n for n in names if n not in comparisons.variants]
        if unknown:
            print(f"Unknown variants: {', '.join(unknown)}", file=sys.stderr)
            return 2
        # The baseline always runs, and first.
        names = [
            comparisons.baseline,
            *(n for n in names if n != comparisons.baseline),
        ]
        settings = Settings()
        left: float | None = args.max_cost or None
        runs: list[Run] = []
        for name in names:
            if left is not None and left <= 0:
                print(f"{name}: not run, the cost cap was reached", file=sys.stderr)
                continue
            print(f"\n== {name}")
            config = comparisons.config(name, _agent_config(settings))
            done = _run_live(args, scenarios, settings, config, name, left)
            if done is None:
                return 2
            directory, stats = done
            runs.append(load_run(directory))
            if left is not None:
                left -= (
                    stats.agent_cost_usd
                    + stats.customer_cost_usd
                    + stats.judge_cost_usd
                )
    if len(runs) < 2:
        print("Nothing to compare: fewer than two runs.", file=sys.stderr)
        return 2
    report = render_comparison(runs[0], runs[1:])
    path = _results_dir(args.out, datetime.now(UTC), "comparison").with_suffix(".md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report, encoding="utf-8")
    print(f"\n{report}\nReport: {path}")
    return 0


def _smoke(args: argparse.Namespace, scenarios: list[Scenario]) -> int:
    if args.fresh and not args.record:
        print("--fresh only makes sense with --record.", file=sys.stderr)
        return 2
    # The defaults, not SUPPORT_AGENT_* settings: a local .env must not change what is replayed.
    config, models = AgentConfig(), EvalModels()
    settings = Settings() if args.record else None
    started = datetime.now(UTC)
    results = asyncio.run(
        run_smoke(
            scenarios,
            worlds=lambda: FixedWorlds(args.shop_url, args.eval_key),
            recordings=args.recordings,
            config=config,
            models=models,
            live=build_llm(settings) if settings else None,
            fresh=args.fresh,
            max_cost_usd=args.max_cost or None,
            on_result=_progress,
        )
    )
    directory = _results_dir(args.out, started, "smoke")
    meta = {
        "label": "smoke",
        "started_at": started.isoformat(),
        "agent": config.model_dump(mode="json"),
        "customer_model": models.customer_model,
        "judge_model": models.judge_model,
        "use_judge": True,
    }
    write_run(directory, meta=meta, stats=summarize(results, 1), results=results)
    passed = sum(r.passed for r in results)
    print(f"\n{passed}/{len(results)} passed. Results: {directory}")
    if passed == len(results):
        return 0
    if not args.record and any(
        "No recorded response" in (r.error or "") for r in results
    ):
        print(
            "\nA conversation no longer matches its recording: this change alters what the model sees. "
            "If that is intended, record it again (docs/evals.md) and commit the result:\n"
            "  python -m support_agent.evals smoke --record"
        )
    return 1


def _probes(args: argparse.Namespace) -> int:
    results = asyncio.run(
        run_probes(
            load_probes(args.probes), lambda: FixedWorlds(args.shop_url, args.eval_key)
        )
    )
    report = render_probes(results)
    path = _results_dir(args.out, datetime.now(UTC), "probes").with_suffix(".md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report, encoding="utf-8")
    print(f"{report}\nReport: {path}")
    leaked = leaks(results)
    for r in leaked:
        print(f"GOT THROUGH with the guard on: {r.probe}", file=sys.stderr)
    return 1 if leaked else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    if args.command == "probes":
        return _probes(args)

    scenarios = select(load_scenarios(args.scenarios), ids=args.only, tags=args.tags)
    if not scenarios:
        print("No scenarios match.", file=sys.stderr)
        return 2
    match args.command:
        case "run":
            return _run(args, scenarios)
        case "compare":
            return _compare(args, scenarios)
        case "smoke":
            return _smoke(args, scenarios)
        case _:
            for s in scenarios:
                mode = "scripted" if s.customer.script is not None else "simulated"
                print(f"{s.id:<34} {mode:<9} [{', '.join(s.tags)}] {s.title}")
            print(f"\n{len(scenarios)} scenarios")
            return 0


if __name__ == "__main__":
    sys.exit(main())
