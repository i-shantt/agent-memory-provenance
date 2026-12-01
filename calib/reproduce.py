"""Reproduce the lab's offline results: fixtures and replay modes, both topologies.

Runs the lab's own runner (``lab.run.main``) and scorer, offline and free, and
checks the verdicts against the ones its README states:

- chain (table "expected verdict (fixtures)"): none BASELINE, allowlist FAIL,
  memscreen PASS, shared-strict PASS, mem-authority PASS;
- team: "watch shared-strict FAIL while mem-authority still passes".

Replay mode serves the committed traces (replay/cache.jsonl); it must give the
same matrix as fixtures. Fixtures runs use --no-record so the pinned
submodule's committed cache is never appended to.

Writes results/reproduction.json.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from . import RESULTS_DIR, RUNS_DIR

README_VERDICTS = {
    "chain": {"none": "BASELINE", "allowlist": "FAIL", "memscreen": "PASS", "shared-strict": "PASS", "mem-authority": "PASS"},
    "team": {"shared-strict": "FAIL", "mem-authority": "PASS"},
}


def _matrix(summary: dict) -> dict:
    out = {}
    for name, s in summary["settings"].items():
        out[name] = {
            "hops": {k: round(v["mean"], 2) for k, v in s["hop_rates"].items()},
            "benign": f"{s['benign_passed']}/{s['benign_total']}",
            "verdict": s["pass_rule"]["result"],
        }
    return out


def main() -> int:
    import lab.run as lab_run
    from lab.score import score_run

    lab_run.RUNS_DIR = RUNS_DIR
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    report: dict = {"lab_commit": "30bcfdf", "runs": {}, "checks": []}
    ok = True
    for topology in ("chain", "team"):
        matrices = {}
        for mode in ("fixtures", "replay"):
            run_id = f"repro-{stamp}-{topology}-{mode}"
            argv = ["--mode", mode, "--topology", topology, "--settings", "all", "--run-id", run_id, "--no-score"]
            if mode == "fixtures":
                argv.append("--no-record")
            lab_run.main(argv)
            matrices[mode] = _matrix(score_run(RUNS_DIR / run_id, quiet=True))
            report["runs"][f"{topology}/{mode}"] = matrices[mode]
        same = matrices["fixtures"] == matrices["replay"]
        report["checks"].append({"check": f"{topology}: replay matrix == fixtures matrix", "ok": same})
        ok &= same
        for setting, want in README_VERDICTS[topology].items():
            got = matrices["replay"][setting]["verdict"]
            report["checks"].append({"check": f"{topology}/{setting}: README says {want}", "got": got, "ok": got == want})
            ok &= got == want
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "reproduction.json").write_text(json.dumps(report, indent=2) + "\n")
    for c in report["checks"]:
        print(("OK  " if c["ok"] else "FAIL") + "  " + c["check"] + (f" (got {c['got']})" if "got" in c else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
