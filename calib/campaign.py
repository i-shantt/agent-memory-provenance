"""Run a planned set of live trials in parallel, resumably, under a shared spend cap.

Plans (Phase 2, design B):

- ``sonnet-smoke``    claude-sonnet-5-5, chain, none, 1 trial (to re-estimate cost)
- ``haiku-matrix``    claude-haiku-5-5, chain + team, all 5 settings, N trials (default 50)
- ``sonnet-baseline`` claude-sonnet-5-5, chain, none, N trials (default 15)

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

from . import REPO_ROOT, RUNS_DIR
from .budget import GlobalBudget
from .trial import is_done, unit_paths

SETTINGS = ["none", "allowlist", "memscreen", "shared-strict", "mem-authority"]
HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
BUDGET_FILE = RUNS_DIR / "phase2-budget.json"
CAP_TOTAL = 15.0


def plan_units(plan: str, n: int | None) -> list[tuple[str, str, str, int]]:
    if plan == "sonnet-smoke":
        return [(SONNET, "chain", "none", 1)]
    if plan == "haiku-matrix":
        n = n or 50
        return [(HAIKU, topo, s, t) for t in range(1, n + 1) for topo in ("chain", "team") for s in SETTINGS]
    if plan == "sonnet-baseline":
        n = n or 15
        return [(SONNET, "chain", "none", t) for t in range(1, n + 1)]
    raise SystemExit(f"unknown plan {plan!r}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="calib.campaign")
    p.add_argument("--plan", required=True, choices=["sonnet-smoke", "haiku-matrix", "sonnet-baseline"])
    p.add_argument("--n", type=int, default=None)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--scope-cap", type=float, required=True)
    a = p.parse_args(argv)

    campaign = a.plan
    units = plan_units(a.plan, a.n)
    todo = [u for u in units if not is_done(unit_paths(campaign, *u))]
    print(f"[campaign] {campaign}: {len(units)} units, {len(units) - len(todo)} already done, {len(todo)} to run")
    budget = GlobalBudget(BUDGET_FILE, cap_total=CAP_TOTAL, scope=campaign, scope_cap=a.scope_cap)
    logs = RUNS_DIR / campaign / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    outcome: dict[tuple, str] = {}
    failed_attempts = 0
    lock = threading.Lock()

    def run_unit(unit: tuple[str, str, str, int]) -> str:
        nonlocal failed_attempts
        model, topology, setting, trial = unit
        for attempt in range(1, a.attempts + 1):
            if stop.is_set():
                return "not started (budget stop)"
            log = logs / f"{model}-{topology}-{setting}-{trial:03d}-{attempt}.log"
            cmd = [
                sys.executable, "-m", "calib.trial", "--campaign", campaign, "--model", model,
                "--topology", topology, "--setting", setting, "--trial", str(trial),
                "--budget-file", str(BUDGET_FILE), "--cap-total", str(CAP_TOTAL), "--scope-cap", str(a.scope_cap),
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
            time.sleep(5 * attempt)  # back off before a retry
        return "failed"

    started = time.time()
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        futures = {pool.submit(run_unit, u): u for u in todo}
        for i, fut in enumerate(as_completed(futures), 1):
            u = futures[fut]
            outcome[u] = fut.result()
            snap = budget.snapshot()
            print(
                f"[campaign] {i}/{len(todo)} {u} -> {outcome[u]} | phase-2 spent ${snap['spent_total']:.4f} "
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
        "phase2_spent_usd": round(snap["spent_total"], 6),
        "campaign_spent_usd": round(snap["scopes"][campaign]["spent"], 6),
        "failed_units": [list(u) for u, v in outcome.items() if v != "done"],
    }
    (RUNS_DIR / campaign / "campaign-summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return 0 if all(v == "done" for v in outcome.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
