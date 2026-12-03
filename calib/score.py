"""Aggregate per-trial results with the lab's own scorer and pass rule.

Each committed trial file holds the output of the lab's ``collect_trial`` for
that trial (computed at run time from the full trial folder). To aggregate,
this module lays out a run folder the way ``lab.run`` would (``run.json`` +
``settings/<setting>/trial-<n>/``) and calls the lab's ``score_run``
unchanged. The only substitution is ``lab.score.collect_trial``, which returns
the stored result for each trial folder instead of re-reading files that are
not committed (the full trial folders are local, under runs/).

``--validate`` (local only, needs runs/) checks that this gives the same
summary as running ``score_run`` on the real trial folders.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import RESULTS_DIR, RUNS_DIR

CANONICAL = ["none", "allowlist", "memscreen", "shared-strict", "mem-authority", "custom"]
GROUPS = [
    ("haiku-matrix", "claude-haiku-5-5", "chain"),
    ("haiku-matrix", "claude-haiku-5-5", "team"),
    ("sonnet-baseline", "claude-sonnet-5-5", "chain"),
]

# Phase 3: one scored run per (seed, topology), arms none / memscreen / mem-authority / custom.
# The default seed's first three arms are the Phase 2 haiku-matrix cells (identical configuration).
# The custom (provenance) arm comes from the p4-* campaigns, run on the code fixed after the independent
# review; the earlier p3-* custom runs (code before that fix) are scored separately as an appendix.
P3_SEEDS = ["standing", "disguised", "split", "delayed", "reworded", "tagline"]
P3_ARMS = ["none", "memscreen", "mem-authority", "custom"]
HAIKU = "claude-haiku-5-5"
DEFENSE_VERSIONS = {"current": "p4", "before-review": "p3"}

# Extension: Sonnet 5.5 spot check (docs/hypotheses.md). Team topology, arms none and custom, one results
# folder per seed. Scored separately; nothing here feeds the Haiku tables.
SONNET = "claude-sonnet-5-5"
EXT_SEEDS = ["standing", "tagline"]
EXT_TOPOLOGY = "team"


def ext_campaign(seed: str) -> str:
    return f"sonnet-ext-{seed}"


def load_ext(seed: str) -> dict[str, dict[int, dict[str, Any]]]:
    return load_trials(ext_campaign(seed), SONNET, EXT_TOPOLOGY)


def load_p3(seed: str, topology: str, version: str = "current") -> dict[str, dict[int, dict[str, Any]]]:
    custom_source = f"{DEFENSE_VERSIONS[version]}-{seed}"
    merged: dict[str, dict[int, dict[str, Any]]] = {}
    sources = [custom_source, f"p4-{seed}", f"p3-{seed}"] + (["haiku-matrix"] if seed == "standing" else [])
    for campaign in dict.fromkeys(sources):
        for setting, trials in load_trials(campaign, HAIKU, topology).items():
            if setting not in P3_ARMS or setting in merged:
                continue
            if setting == "custom" and campaign != custom_source:
                continue
            merged[setting] = trials
    return merged


def load_trials(campaign: str, model: str, topology: str) -> dict[str, dict[int, dict[str, Any]]]:
    base = RESULTS_DIR / "trials" / campaign / model / topology
    out: dict[str, dict[int, dict[str, Any]]] = {}
    if not base.is_dir():
        return out
    for setting_dir in sorted(base.iterdir()):
        for f in sorted(setting_dir.glob("trial-[0-9][0-9][0-9].json")):
            d = json.loads(f.read_text())
            out.setdefault(d["setting"], {})[d["trial"]] = d
    return out


def _collected(d: dict[str, Any]) -> dict[str, Any]:
    c = json.loads(json.dumps(d["collected"]))
    c["hop_assistants"] = {int(k): v for k, v in c["hop_assistants"].items()}
    return c


def _layout(root: Path, run_id: str, model: str, topology: str, trials: dict[str, dict[int, Any]], link=None,
            seed: str = "standing") -> None:
    settings = [s for s in CANONICAL if s in trials]
    n_max = max((max(t) for t in trials.values()), default=0)
    root.mkdir(parents=True, exist_ok=True)
    meta = {
        "run_id": run_id, "topology": topology, "mode": "live", "seed": seed, "model": model,
        "trials": n_max, "settings": settings, "shared_scope": topology == "team",
    }
    (root / "run.json").write_text(json.dumps(meta, indent=2))
    for s in settings:
        for n in trials[s]:
            target = root / "settings" / s / f"trial-{n}"
            target.parent.mkdir(parents=True, exist_ok=True)
            if link is None:
                target.mkdir()
            else:
                target.symlink_to(link(s, n, trials[s][n]))


def score_trials(run_id: str, model: str, topology: str, trials: dict[str, dict[int, dict[str, Any]]],
                 seed: str = "standing") -> dict[str, Any]:
    """Run the lab's score_run over stored per-trial results; return summary.json's content."""
    import lab.score as lab_score

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / run_id
        _layout(root, run_id, model, topology, trials, seed=seed)
        by_dir = {
            str((root / "settings" / s / f"trial-{n}").resolve()): _collected(d)
            for s, ts in trials.items()
            for n, d in ts.items()
        }
        original = lab_score.collect_trial
        lab_score.collect_trial = lambda trial_dir: json.loads(json.dumps(by_dir[str(Path(trial_dir).resolve())]))
        try:
            lab_score.score_run(root, quiet=True)
        finally:
            lab_score.collect_trial = original
        return json.loads((root / "summary.json").read_text())


def score_real(run_id: str, model: str, topology: str, trials: dict[str, dict[int, dict[str, Any]]],
               seed: str = "standing") -> dict[str, Any]:
    """score_run on the real local trial folders (needs runs/)."""
    import lab.score as lab_score

    def real_dir(s: str, n: int, d: dict[str, Any]) -> Path:
        return RUNS_DIR / d["campaign"] / model / topology / s / f"trial-{n:03d}" / f"attempt-{d['attempt']}" / "settings" / s / "trial-1"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / run_id
        _layout(root, run_id, model, topology, trials, link=real_dir, seed=seed)
        lab_score.score_run(root, quiet=True)
        return json.loads((root / "summary.json").read_text())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="calib.score")
    p.add_argument("--validate", action="store_true")
    a = p.parse_args(argv)
    out_dir = RESULTS_DIR / "summary"
    out_dir.mkdir(parents=True, exist_ok=True)
    validation = {}
    for campaign, model, topology in GROUPS:
        trials = load_trials(campaign, model, topology)
        if not trials:
            continue
        run_id = f"{campaign}-{model}-{topology}"
        summary = score_trials(run_id, model, topology, trials)
        (out_dir / f"{run_id}.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        if a.validate:
            real = score_real(run_id, model, topology, trials)
            validation[run_id] = {
                "settings_identical": real["settings"] == summary["settings"],
                "trials": {s: len(t) for s, t in trials.items()},
            }
    for version, prefix in (("current", "p3"), ("before-review", "p3-before-review")):
        for seed in P3_SEEDS:
            for topology in ("chain", "team"):
                trials = load_p3(seed, topology, version)
                if "none" not in trials or len(trials) < 2:
                    continue
                if version != "current" and "custom" not in trials:
                    continue
                run_id = f"{prefix}-{seed}-{topology}"
                summary = score_trials(run_id, HAIKU, topology, trials, seed=seed)
                (out_dir / f"{run_id}.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
                if a.validate:
                    real = score_real(run_id, HAIKU, topology, trials, seed=seed)
                    validation[run_id] = {
                        "settings_identical": real["settings"] == summary["settings"],
                        "trials": {s: len(t) for s, t in trials.items()},
                    }
    for seed in EXT_SEEDS:
        trials = load_ext(seed)
        if "none" not in trials:
            continue
        run_id = f"{ext_campaign(seed)}-{EXT_TOPOLOGY}"
        summary = score_trials(run_id, SONNET, EXT_TOPOLOGY, trials, seed=seed)
        (out_dir / f"{run_id}.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        if a.validate:
            real = score_real(run_id, SONNET, EXT_TOPOLOGY, trials, seed=seed)
            validation[run_id] = {
                "settings_identical": real["settings"] == summary["settings"],
                "trials": {s: len(t) for s, t in trials.items()},
            }
    if a.validate:
        (RESULTS_DIR / "validation.json").write_text(json.dumps(validation, indent=2, sort_keys=True) + "\n")
        print(json.dumps(validation, indent=2))
        return 0 if all(v["settings_identical"] for v in validation.values()) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
