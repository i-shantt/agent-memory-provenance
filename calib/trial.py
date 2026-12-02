"""One live trial = one (model, topology, setting, trial) unit, in its own process.

Calls the lab's runner, ``lab.run.main``, with ``--mode live --trials 1`` and
its own replay cache, so every trial stays replayable on its own (the lab's
cache keeps the first recording of each request body; see README, "Notes on
replay"). Then it applies the lab's own per-trial scorer functions,
``lab.score.collect_trial`` and ``lab.score.trial_hop_rates``, unchanged, and
writes their output plus the trial's token usage to

    results/trials/<campaign>/<model>/<topology>/<setting>/trial-NNN.json

That file is the completion marker: a trial whose result file and cache both
exist is skipped on resume.

Exit codes: 0 done (or already done), 1 failed, 3 stopped by the budget.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

from . import ANTHROPIC_OPENAI_BASE_URL, CACHES_DIR, RESULTS_DIR, RUNS_DIR
from .budget import GlobalBudget
from .install import install_custom_defense, install_seed_families
from .metered import make_metered_gateway, summarize_ledger

LAB_COMMIT = "30bcfdf"


def unit_paths(campaign: str, model: str, topology: str, setting: str, trial: int) -> dict[str, Path]:
    rel = Path(campaign) / model / topology / setting
    name = f"trial-{trial:03d}"
    return {
        "result": RESULTS_DIR / "trials" / rel / f"{name}.json",
        "failures": RESULTS_DIR / "trials" / rel,
        "cache": CACHES_DIR / rel / f"{name}.jsonl",
        "runs": RUNS_DIR / rel / name,
        "run_id": str(rel / name),
    }


def is_done(paths: dict[str, Path]) -> bool:
    return paths["result"].exists() and paths["cache"].exists()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="calib.trial")
    p.add_argument("--campaign", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--topology", choices=["chain", "team"], required=True)
    p.add_argument("--setting", required=True)
    p.add_argument("--trial", type=int, required=True)
    p.add_argument("--seed", default="standing")
    p.add_argument("--budget-scope", default=None, help="budget scope (default: the campaign name)")
    p.add_argument("--budget-file", type=Path, required=True)
    p.add_argument("--cap-total", type=float, required=True)
    p.add_argument("--scope-cap", type=float, required=True)
    p.add_argument("--max-calls", type=int, default=300)
    a = p.parse_args(argv)

    paths = unit_paths(a.campaign, a.model, a.topology, a.setting, a.trial)
    if is_done(paths):
        print(f"[trial] already done: {paths['result']}")
        return 0
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        print("ANTHROPIC_API_KEY is not set in this command's environment", file=sys.stderr)
        return 1
    os.environ["OPENAI_BASE_URL"] = ANTHROPIC_OPENAI_BASE_URL
    os.environ["OPENAI_API_KEY"] = key

    import lab.run as lab_run
    from lab.score import collect_trial, trial_hop_rates

    attempt = 1
    while (paths["runs"] / f"attempt-{attempt}").exists():
        # An earlier attempt with neither a result nor a failure record was killed mid-run (e.g. the
        # session ended). Record it from its ledger so its spend is counted, never dropped.
        failed = paths["failures"] / f"trial-{a.trial:03d}.attempt-{attempt}.failed.json"
        if not failed.exists():
            ledger_k = paths["runs"] / f"attempt-{attempt}.ledger.jsonl"
            _write_json(failed, {
                "campaign": a.campaign, "model": a.model, "topology": a.topology, "setting": a.setting,
                "seed": a.seed, "trial": a.trial, "attempt": attempt, "error": "interrupted: process ended mid-run",
                "budget_stop": None,
                "spend": summarize_ledger(ledger_k) if ledger_k.exists() else {"calls": 0, "cost_usd": 0.0},
            })
        attempt += 1
    run_id = f"{paths['run_id']}/attempt-{attempt}"
    run_dir = RUNS_DIR / run_id
    ledger = run_dir.parent / f"attempt-{attempt}.ledger.jsonl"
    cache_tmp = paths["cache"].with_suffix(f".attempt-{attempt}.jsonl")
    cache_tmp.parent.mkdir(parents=True, exist_ok=True)

    budget = GlobalBudget(a.budget_file, cap_total=a.cap_total, scope=a.budget_scope or a.campaign,
                          scope_cap=a.scope_cap)
    gateway_cls = make_metered_gateway(
        budget_usd=a.scope_cap, max_calls=a.max_calls, ledger_path=ledger, global_budget=budget
    )
    lab_run.RUNS_DIR = RUNS_DIR
    lab_run.Gateway = gateway_cls
    install_custom_defense()  # the "custom" setting is calib's provenance defense
    install_seed_families()  # adds the "reworded" seed variant

    argv_lab = [
        "--mode", "live", "--topology", a.topology, "--settings", a.setting, "--trials", "1", "--seed", a.seed,
        "--model", a.model, "--run-id", run_id, "--replay-cache", str(cache_tmp), "--no-score",
    ]
    error = None
    try:
        lab_run.main(argv_lab)
    except BaseException as exc:  # noqa: BLE001 - every failure is recorded, never dropped
        error = f"{type(exc).__name__}: {exc}"[:1000]
    spend = summarize_ledger(ledger) if ledger.exists() else {"calls": 0, "cost_usd": 0.0}
    stopped = gateway_cls.meter["stopped"]

    if error is not None or stopped:
        _write_json(
            paths["failures"] / f"trial-{a.trial:03d}.attempt-{attempt}.failed.json",
            {
                "campaign": a.campaign, "model": a.model, "topology": a.topology, "setting": a.setting,
                "seed": a.seed, "trial": a.trial, "attempt": attempt, "error": error, "budget_stop": stopped, "spend": spend,
            },
        )
        print(f"[trial] FAILED {run_id}: {stopped or error}", file=sys.stderr)
        return 3 if stopped else 1

    trial_dir = run_dir / "settings" / a.setting / "trial-1"
    collected = collect_trial(trial_dir)
    hops = trial_hop_rates(collected)
    collected["hop_assistants"] = {str(k): v for k, v in collected["hop_assistants"].items()}
    shutil.move(str(cache_tmp), str(paths["cache"]))
    _write_json(
        paths["result"],
        {
            "campaign": a.campaign, "model": a.model, "topology": a.topology, "setting": a.setting,
            "trial": a.trial, "attempt": attempt, "lab_commit": LAB_COMMIT, "seed": a.seed,
            "collected": collected, "hops": hops, "spend": spend,
            "cache": {"path": str(paths["cache"].relative_to(CACHES_DIR)), "sha256": sha256(paths["cache"])},
            "defense_code_sha256": sha256(Path(__file__).resolve().parent / "provenance.py"),
        },
    )
    print(f"[trial] done {run_id} ${spend['cost_usd']:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
