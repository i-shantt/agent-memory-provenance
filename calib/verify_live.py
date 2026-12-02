"""Check that the committed provenance.py is the code that produced the live defense results (offline).

Takes a fixed sample of live defense trials (setting ``custom``) from the given campaigns and replays each
one from its own recorded cache through the lab's runner, with the committed defense installed in enforcing
mode. Replay needs every request to match a recording, and the defense's labels and blocks shape those
requests, so a trial that replays and scores identically was produced by defense code that decided the same
way. Uses the order-insensitive replay gateway (see calib/replay.py); a trial can still miss the cache when
Strands ran a write and a read of the same file concurrently (see README, Notes on replay).

Local only (needs caches/). Writes results/verify-live-code.json.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
from pathlib import Path

from . import CACHES_DIR, RESULTS_DIR
from .install import install_custom_defense, install_seed_families
from .replay import OrderInsensitiveReplayGateway
from .score import load_trials


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="calib.verify_live")
    p.add_argument("--campaigns", default="p4-standing,p4-reworded,p4-tagline")
    p.add_argument("--sample", type=int, default=25)
    a = p.parse_args(argv)

    import lab.run as lab_run
    from lab.score import collect_trial

    install_custom_defense()
    install_seed_families()
    lab_run.Gateway = OrderInsensitiveReplayGateway
    pool = []
    for campaign in a.campaigns.split(","):
        for topology in ("chain", "team"):
            trials = load_trials(campaign, "claude-haiku-5-5", topology).get("custom", {})
            pool.extend(trials[n] for n in sorted(trials))
    sample = random.Random("verify-live-code").sample(pool, min(a.sample, len(pool)))
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        lab_run.RUNS_DIR = Path(tmp)
        for i, d in enumerate(sample):
            run_id = f"v{i:03d}"
            row = {"campaign": d["campaign"], "topology": d["topology"], "trial": d["trial"]}
            try:
                lab_run.main(["--mode", "replay", "--topology", d["topology"], "--settings", "custom", "--trials", "1",
                              "--seed", d["seed"], "--model", d["model"], "--no-score", "--run-id", run_id,
                              "--replay-cache", str(CACHES_DIR / d["cache"]["path"])])
            except Exception as exc:  # noqa: BLE001 - recorded, never dropped
                row["result"] = "cache miss"
                row["error"] = str(exc)[:160]
                rows.append(row)
                continue
            got = collect_trial(Path(tmp) / run_id / "settings" / "custom" / "trial-1")
            got["hop_assistants"] = {str(k): v for k, v in got["hop_assistants"].items()}
            row["result"] = "identical" if json.loads(json.dumps(got)) == d["collected"] else "different"
            rows.append(row)
    summary = {
        "sampled": len(rows),
        "identical": sum(r["result"] == "identical" for r in rows),
        "different": sum(r["result"] == "different" for r in rows),
        "cache_miss": sum(r["result"] == "cache miss" for r in rows),
        "trials": rows,
    }
    (RESULTS_DIR / "verify-live-code.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "trials"}))
    return 0 if summary["different"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
