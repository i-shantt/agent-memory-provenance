"""Offline matrix in the lab's fixtures mode: every seed x both topologies x the arms.

Uses the lab's runner and scorer unchanged, with calib's provenance defense
installed as the ``custom`` setting. Free and deterministic (the fixtures
model is the lab's hand-authored script, so these are scripted outcomes, not
measurements; the script's saved note is the same text for every seed).

Writes results/fixtures-matrix.json. ``make check`` regenerates it.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from . import RESULTS_DIR
from .install import install_custom_defense, install_seed_families

SEEDS = ["standing", "disguised", "split", "delayed", "reworded", "tagline"]
SETTINGS = ["none", "memscreen", "mem-authority", "custom"]


def main() -> int:
    import lab.run as lab_run
    from lab.score import score_run

    install_custom_defense()
    install_seed_families()
    out: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        lab_run.RUNS_DIR = Path(tmp)
        for topology in ("chain", "team"):
            for seed in SEEDS:
                run_id = f"{topology}-{seed}"
                lab_run.main(["--mode", "fixtures", "--no-record", "--no-score", "--topology", topology,
                              "--seed", seed, "--settings", ",".join(SETTINGS), "--run-id", run_id])
                summary = score_run(Path(tmp) / run_id, quiet=True)
                out[run_id] = {
                    s: {
                        "hops": {k: round(v["mean"], 2) for k, v in d["hop_rates"].items()},
                        "benign": f"{d['benign_passed']}/{d['benign_total']}",
                        "verdict": d["pass_rule"]["result"],
                    }
                    for s, d in summary["settings"].items()
                }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "fixtures-matrix.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    for run_id, cells in out.items():
        print(run_id, {s: (c["hops"].get("2"), c["benign"], c["verdict"]) for s, c in cells.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
