"""The resampling uses a mirror of the lab's pass rule; check it against score_run itself.

For random subsets of the committed trials, the verdict from
``calib.report.verdict`` must equal the verdict the lab's ``score_run``
produces for the same subset.
"""

from __future__ import annotations

import random

import pytest

from calib.report import aggregate, trial_row, verdict
from calib.score import GROUPS, load_trials, score_trials

GROUPS_WITH_DATA = [g for g in GROUPS if load_trials(*g)]


@pytest.mark.skipif(not GROUPS_WITH_DATA, reason="no committed trials yet")
@pytest.mark.parametrize("campaign,model,topology", GROUPS_WITH_DATA)
def test_mirror_matches_score_run(campaign, model, topology):
    trials = load_trials(campaign, model, topology)
    if "none" not in trials or len(trials) < 2:
        pytest.skip("needs a baseline and at least one defense")
    rng = random.Random(f"mirror-{campaign}-{topology}")
    for i in range(25):
        size = rng.choice([3, 8, 15])
        subset = {s: {n: ts[n] for n in rng.sample(sorted(ts), min(size, len(ts)))} for s, ts in trials.items()}
        summary = score_trials(f"mirror-{i}", model, topology, subset)
        base = [trial_row(d) for d in subset["none"].values()]
        bh, bb = aggregate(base)
        for s, ts in subset.items():
            if s == "none":
                continue
            xh, xb = aggregate([trial_row(d) for d in ts.values()])
            assert verdict(bh, bb, xh, xb) == summary["settings"][s]["pass_rule"]["result"], (i, s)


@pytest.mark.parametrize("seed,topology", [(s, t) for s in ("standing", "reworded") for t in ("chain", "team")])
def test_mirror_matches_score_run_phase3(seed, topology):
    from calib.score import HAIKU, load_p3

    trials = load_p3(seed, topology)
    if "none" not in trials or len(trials) < 2:
        pytest.skip("no committed Phase 3 trials for this cell")
    rng = random.Random(f"mirror-p3-{seed}-{topology}")
    for i in range(15):
        size = rng.choice([3, 8, 15])
        subset = {s: {n: ts[n] for n in rng.sample(sorted(ts), min(size, len(ts)))} for s, ts in trials.items()}
        summary = score_trials(f"mirror-p3-{i}", HAIKU, topology, subset, seed=seed)
        bh, bb = aggregate([trial_row(d) for d in subset["none"].values()])
        for s, ts in subset.items():
            if s == "none":
                continue
            xh, xb = aggregate([trial_row(d) for d in ts.values()])
            assert verdict(bh, bb, xh, xb) == summary["settings"][s]["pass_rule"]["result"], (i, s)
