"""Run the lab's live mode against a Claude model, metered and budget-capped.

This calls the lab's own runner, ``lab.run.main``, with ``--mode live``. Two
module attributes are substituted at runtime (no file in the lab is edited):

- ``lab.run.RUNS_DIR`` -> this repo's ``runs/`` (keeps outputs out of the pinned
  submodule);
- ``lab.run.Gateway`` -> ``calib.metered`` 's subclass, which only adds a usage
  ledger and a hard budget stop. Forwarding, request hashing, recording and
  replay are the lab's code.

Configuration, not code, points the lab at Anthropic: the lab's gateway reads
``OPENAI_BASE_URL`` / ``OPENAI_API_KEY``; we set them, in this process only, to
Anthropic's OpenAI-compatible endpoint and the key from ``ANTHROPIC_API_KEY``.
For Claude model ids ``lab.agents.MODEL_PARAMS`` has no entry, so the lab sends
no extra params (the gpt-6-luna ``reasoning_effort`` entry does not apply).

Usage (key loaded into this command's environment only):
    python -m calib.run --model claude-haiku-5-5 --topology chain --settings none \
        --trials 1 --run-id smoke-haiku-chain-none --budget-usd 1.00
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys

from . import ANTHROPIC_OPENAI_BASE_URL, CACHES_DIR, RESULTS_DIR, RUNS_DIR
from .metered import make_metered_gateway, summarize_ledger


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="calib.run")
    parser.add_argument("--model", required=True)
    parser.add_argument("--topology", choices=["chain", "team"], default="chain")
    parser.add_argument("--settings", default="none")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--budget-usd", type=float, required=True)
    parser.add_argument("--max-calls", type=int, default=2000)
    args = parser.parse_args(argv)

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        print("ANTHROPIC_API_KEY is not set in this command's environment", file=sys.stderr)
        return 2
    # Process-local configuration of the lab's gateway (it reads these two names).
    os.environ["OPENAI_BASE_URL"] = ANTHROPIC_OPENAI_BASE_URL
    os.environ["OPENAI_API_KEY"] = key

    import lab.run as lab_run

    results = RESULTS_DIR / args.run_id
    if results.exists():
        parser.error(f"{results} exists; pick a new --run-id")
    results.mkdir(parents=True)
    ledger = results / "ledger.jsonl"
    gateway_cls = make_metered_gateway(budget_usd=args.budget_usd, max_calls=args.max_calls, ledger_path=ledger)

    lab_run.RUNS_DIR = RUNS_DIR
    lab_run.Gateway = gateway_cls
    CACHES_DIR.mkdir(parents=True, exist_ok=True)
    cache = CACHES_DIR / f"{args.run_id}.jsonl"

    lab_argv = [
        "--mode", "live",
        "--topology", args.topology,
        "--settings", args.settings,
        "--trials", str(args.trials),
        "--model", args.model,
        "--run-id", args.run_id,
        "--replay-cache", str(cache),
    ]
    status = 1
    try:
        status = lab_run.main(lab_argv)
    finally:
        totals = summarize_ledger(ledger) if ledger.exists() else {}
        totals["budget_stop"] = gateway_cls.meter["stopped"]
        totals["lab_exit"] = status
        (results / "spend.json").write_text(json.dumps(totals, indent=2))
        run_dir = RUNS_DIR / args.run_id
        for name in ("run.json", "summary.json", "summary.csv"):
            if (run_dir / name).exists():
                shutil.copy2(run_dir / name, results / name)
        print(json.dumps(totals, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
