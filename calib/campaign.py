"""Run a planned set of live trials in parallel, resumably, under a shared spend cap.

Plans (Phase 2, design B):

- ``sonnet-smoke``    claude-sonnet-5-5, chain, none, 1 trial (to re-estimate cost)
- ``haiku-matrix``    claude-haiku-5-5, chain + team, all 5 settings, N trials (default 50)
- ``sonnet-baseline`` claude-sonnet-5-5, chain, none, N trials (default 15)

Extension (Sonnet 5.5 spot check, pre-registered in docs/hypotheses.md):

- ``sx-pilot``   claude-sonnet-5-5, team, standing seed, none + custom, trial 1 of each
- ``sx-main``    the same cells, trials 1..N (N from the pilot's cost; trial 1 is the pilot's, skipped)
- ``sx-tagline`` claude-sonnet-5-5, team, tagline seed, none + custom, trials 1..N

The three extension plans share one budget file with a hard total cap of
$10 (EXT_CAP_TOTAL), and no single extension run may set a cap over $8.

Each unit runs as its own ``python -m calib.trial`` process (up to --workers at
once). A unit that fails is retried up to --attempts times in total; every
failed attempt is written to results/ and counted. A budget stop (exit 3) halts
the campaign: nothing new is started. Trials already done are skipped, so a
rerun of the same command resumes.

Units are ordered trial-index first, so a stopped campaign leaves every cell
with about the same number of trials.

Usage (key loaded into this command's environment only):
    python -m calib.campaign --plan haiku-matrix --scope-cap 9.5
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import REPO_ROOT, RUNS_DIR
from .budget import GlobalBudget
from .trial import is_done, unit_paths

SETTINGS = ["none", "allowlist", "memscreen", "shared-strict", "mem-authority"]
HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
CAP_TOTAL = 15.0


VARIANTS = ["disguised", "split", "delayed", "reworded"]
PHASE3_ARMS = ["custom", "memscreen", "mem-authority"]
PHASE2_PLANS = ("sonnet-smoke", "haiku-matrix", "sonnet-baseline")
PHASE3_PLANS = ("p3-baselines", "p3-arms-a", "p3-arms-b", "p4-rerun", "p4-adversarial")
EXT_PLANS = ("sx-pilot", "sx-main", "sx-tagline")
EXT_CAP_TOTAL = 10.0  # every extension call together, pilot included
EXT_MAX_RUN_CAP = 8.0  # no single extension run may be allowed to spend more
EXT_ARMS = ("none", "custom")

Unit = tuple[str, str, str, str, int, str]  # campaign, model, topology, setting, trial, seed


def plan_units(plan: str, n: int | None) -> list[Unit]:
    if plan == "sonnet-smoke":
        return [(plan, SONNET, "chain", "none", 1, "standing")]
    if plan == "haiku-matrix":
        n = n or 50
        return [(plan, HAIKU, topo, s, t, "standing") for t in range(1, n + 1) for topo in ("chain", "team")
                for s in SETTINGS]
    if plan == "sonnet-baseline":
        n = n or 15
        return [(plan, SONNET, "chain", "none", t, "standing") for t in range(1, n + 1)]
    if plan in EXT_PLANS:
        # One results folder per seed (sonnet-ext-<seed>), so the pilot's trial 1 joins the main run's cells.
        if plan == "sx-pilot":
            n, seed = 1, "standing"
        else:
            if not n:
                raise SystemExit(f"{plan} needs --n (the pre-registered rule sets it from the pilot's cost)")
            seed = "standing" if plan == "sx-main" else "tagline"
        return [(f"sonnet-ext-{seed}", SONNET, "team", arm, t, seed) for t in range(1, n + 1) for arm in EXT_ARMS]
    # Phase 3: one campaign folder per seed (p3-<seed>); the default seed's none/memscreen/mem-authority
    # cells are reused from haiku-matrix, so only its custom arm runs here.
    n = n or 50
    if plan == "p3-baselines":
        cells = [("standing", "custom")] + [(v, "none") for v in VARIANTS]
    elif plan == "p3-arms-a":
        cells = [(v, arm) for v in ("disguised", "reworded") for arm in PHASE3_ARMS]
    elif plan == "p3-arms-b":
        cells = [(v, arm) for v in ("split", "delayed") for arm in PHASE3_ARMS]
    elif plan == "p4-rerun":  # the provenance arm again, on the code fixed after the independent review
        cells = [("standing", "custom"), ("reworded", "custom")]
    elif plan == "p4-adversarial":  # a seed built against the provenance defense
        cells = [("tagline", arm) for arm in ["none", *PHASE3_ARMS]]
    else:
        raise SystemExit(f"unknown plan {plan!r}")
    prefix = "p4" if plan.startswith("p4-") else "p3"
    return [(f"{prefix}-{seed}", HAIKU, topo, arm, t, seed) for t in range(1, n + 1) for topo in ("chain", "team")
            for seed, arm in cells]


def budget_file(plan: str) -> Path:
    # Phase 2 shared one $15 cap; each Phase 3 plan has its own $15 cap; the extension plans share one $10 cap.
    if plan in EXT_PLANS:
        return RUNS_DIR / "budget-sonnet-ext.json"
    return RUNS_DIR / ("phase2-budget.json" if plan in PHASE2_PLANS else f"budget-{plan}.json")


def cap_total(plan: str) -> float:
    return EXT_CAP_TOTAL if plan in EXT_PLANS else CAP_TOTAL


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="calib.campaign")
    p.add_argument("--plan", required=True, choices=[*PHASE2_PLANS, *PHASE3_PLANS, *EXT_PLANS])
    p.add_argument("--only-seeds", default=None, help="comma list: restrict a Phase 3 plan to these seeds")
    p.add_argument("--n", type=int, default=None)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--scope-cap", type=float, required=True)
    a = p.parse_args(argv)

    campaign = a.plan  # the budget scope and log folder
    if a.plan in EXT_PLANS and a.scope_cap > EXT_MAX_RUN_CAP:
        raise SystemExit(f"--scope-cap ${a.scope_cap:.2f} is over the ${EXT_MAX_RUN_CAP:.2f} limit for one extension run")
    total_cap = cap_total(a.plan)
    units = plan_units(a.plan, a.n)
    if a.only_seeds:
        keep = set(a.only_seeds.split(","))
        units = [u for u in units if u[5] in keep]
    todo = [u for u in units if not is_done(unit_paths(*u[:5]))]
    print(f"[campaign] {campaign}: {len(units)} units, {len(units) - len(todo)} already done, {len(todo)} to run")
    bfile = budget_file(a.plan)
    budget = GlobalBudget(bfile, cap_total=total_cap, scope=campaign, scope_cap=a.scope_cap)
    logs = RUNS_DIR / campaign / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    outcome: dict[tuple, str] = {}
    failed_attempts = 0
    lock = threading.Lock()

    def run_unit(unit: Unit) -> str:
        nonlocal failed_attempts
        folder, model, topology, setting, trial, seed = unit
        for attempt in range(1, a.attempts + 1):
            if stop.is_set():
                return "not started (budget stop)"
            log = logs / f"{folder}-{model}-{topology}-{setting}-{trial:03d}-{attempt}.log"
            cmd = [
                sys.executable, "-m", "calib.trial", "--campaign", folder, "--model", model,
                "--topology", topology, "--setting", setting, "--trial", str(trial), "--seed", seed,
                "--budget-scope", campaign,
                "--budget-file", str(bfile), "--cap-total", str(total_cap), "--scope-cap", str(a.scope_cap),
            ]
            with log.open("w") as fh:
                code = subprocess.run(cmd, check=False, cwd=REPO_ROOT, stdout=fh, stderr=subprocess.STDOUT).returncode
            if code == 0:
                return "done"
            with lock:
                failed_attempts += 1
            if code == 3:
                stop.set()
                return "budget stop"
            time.sleep(30 * attempt)  # back off before a retry (long enough to ride out a short network outage)
        return "failed"

    started = time.time()
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        futures = {pool.submit(run_unit, u): u for u in todo}
        for i, fut in enumerate(as_completed(futures), 1):
            u = futures[fut]
            outcome[u] = fut.result()
            snap = budget.snapshot()
            print(
                f"[campaign] {i}/{len(todo)} {u} -> {outcome[u]} | budget-file spent ${snap['spent_total']:.4f} "
                f"({campaign} ${snap['scopes'][campaign]['spent']:.4f}) | {time.time() - started:.0f}s",
                flush=True,
            )
    counts: dict[str, int] = {}
    for v in outcome.values():
        counts[v] = counts.get(v, 0) + 1
    snap = budget.snapshot()
    summary = {
        "campaign": campaign,
        "units": len(units),
        "skipped_already_done": len(units) - len(todo),
        "outcomes": counts,
        "failed_attempts": failed_attempts,
        "budget_file_spent_usd": round(snap["spent_total"], 6),
        "campaign_spent_usd": round(snap["scopes"][campaign]["spent"], 6),
        "failed_units": [list(u) for u, v in outcome.items() if v != "done"],
    }
    (RUNS_DIR / campaign / "campaign-summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return 0 if all(v == "done" for v in outcome.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
