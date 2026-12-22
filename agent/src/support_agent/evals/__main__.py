"""Command line for the eval harness.

    python -m support_agent.evals list
    python -m support_agent.evals run [-k 3] [--only cancel-] [--tags adversarial] [--set guard_enabled=false]

A run needs a shop started with the eval endpoint on (see docs/evals.md) and model credentials. The agent
reads its usual SUPPORT_AGENT_* settings (models, effort, cache mode); --set overrides any AgentConfig
field for this run. Results go to evals/results/<time>-<label>/.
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
from .metrics import summarize
from .report import write_run
from .runner import EvalModels, SuiteOptions, TrialResult, run_suite
from .scenario import load_scenarios, select
from .world import LiveWorlds

DEFAULT_SCENARIOS = Path("evals/scenarios")
DEFAULT_RESULTS = Path("evals/results")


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

    scenario_args(sub.add_parser("list", help="list the scenarios"))

    run = sub.add_parser("run", help="run scenarios against a live shop")
    scenario_args(run)
    run.add_argument(
        "-k", "--trials", type=int, default=1, help="trials per scenario (pass^k)"
    )
    run.add_argument("--concurrency", type=int, default=4)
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
    run.add_argument("--customer-model", default="claude-haiku-5-5")
    run.add_argument("--judge-model", default="claude-haiku-5-5")
    run.add_argument(
        "--no-judge",
        action="store_true",
        help="skip the LLM judge (deterministic graders only)",
    )
    run.add_argument(
        "--max-cost",
        type=float,
        default=1.0,
        help="stop starting trials after this many USD (0: no cap)",
    )
    run.add_argument(
        "--fail-under",
        type=float,
        default=None,
        help="exit 1 when pass@1 is below this fraction",
    )
    run.add_argument(
        "--shop-url", default=os.environ.get("EVAL_SHOP_URL", "http://localhost:5099")
    )
    run.add_argument("--eval-key", default=os.environ.get("EVAL_KEY", "local-eval"))
    run.add_argument("--out", type=Path, default=DEFAULT_RESULTS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    scenarios = select(load_scenarios(args.scenarios), ids=args.only, tags=args.tags)
    if not scenarios:
        print("No scenarios match.", file=sys.stderr)
        return 2

    if args.command == "list":
        for s in scenarios:
            mode = "scripted" if s.customer.script is not None else "simulated"
            print(f"{s.id:<34} {mode:<9} [{', '.join(s.tags)}] {s.title}")
        print(f"\n{len(scenarios)} scenarios")
        return 0

    logging.basicConfig(
        level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    settings = Settings()
    agent_fields = settings.model_dump(include=set(AgentConfig.model_fields))
    config = AgentConfig.model_validate({**agent_fields, **_overrides(args.overrides)})
    llm = build_llm(settings)
    models = EvalModels(
        args.customer_model, args.judge_model, use_judge=not args.no_judge
    )
    options = SuiteOptions(
        trials=args.trials,
        concurrency=args.concurrency,
        max_cost_usd=args.max_cost or None,
    )
    started = datetime.now(UTC)
    print(
        f"Running {len(scenarios)} scenarios x {args.trials} against {args.shop_url} "
        f"({config.orchestration}, guard {'on' if config.guard_enabled else 'off'}, "
        f"{config.specialist_model}; cache {settings.llm_cache_mode})"
    )

    def progress(result: TrialResult) -> None:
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

    results, skipped = asyncio.run(
        run_suite(
            scenarios,
            worlds=LiveWorlds(args.shop_url, args.eval_key, retry=settings.retry),
            agent_llm=llm,
            config=config,
            eval_llm=llm,
            models=models,
            options=options,
            on_result=progress,
        )
    )
    if not results:
        print("No trial ran.", file=sys.stderr)
        return 2
    stats = summarize(results, args.trials)
    label = args.label.strip().replace(" ", "-")
    directory = args.out / (
        started.strftime("%Y%m%d-%H%M%S") + (f"-{label}" if label else "")
    )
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
    if args.fail_under is not None and stats.pass_at_1 < args.fail_under:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
