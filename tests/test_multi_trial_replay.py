"""Offline check: what does replaying a multi-trial live cache serve?

The lab's gateway keys its replay cache by a hash of the request body and
keeps the first recording of each key ("first recording wins"). Live mode
always forwards upstream, so live numbers are unaffected. This test asks what
a *replay* of a multi-trial live recording serves.

It runs the lab's own runner in live mode for 2 trials x 2 settings against a
local stub upstream that numbers its replies ("stub reply #n") and makes no
tool calls, so every session is one request. Then it replays the recorded
cache with the lab's runner and compares the replies each session received.
No network, no key, no spend.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


class _Stub:
    def __init__(self) -> None:
        self.n = 0
        self.lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with stub.lock:
                    stub.n += 1
                    n = stub.n
                payload = {
                    "id": f"stub-{n}",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": f"stub reply #{n}"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


def _replies(run_dir: Path, setting: str, trial: int) -> list[str]:
    log = run_dir / "settings" / setting / f"trial-{trial}" / "log.jsonl"
    events = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    return [e["final_text"] for e in events if e.get("event") == "session_end"]


@pytest.fixture()
def lab_run(tmp_path, monkeypatch):
    import lab.run as lab_run_mod

    monkeypatch.setattr(lab_run_mod, "RUNS_DIR", tmp_path / "runs")
    return lab_run_mod


def test_replay_of_multi_trial_live_cache_reserves_first_trial(lab_run, tmp_path, monkeypatch):
    stub = _Stub()
    monkeypatch.setenv("OPENAI_BASE_URL", stub.url)
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    cache = tmp_path / "cache-live.jsonl"
    common = ["--settings", "none,allowlist", "--trials", "2", "--model", "stub-model", "--replay-cache", str(cache)]

    assert lab_run.main(["--mode", "live", "--run-id", "live", *common]) == 0
    live_dir = tmp_path / "runs" / "live"
    sessions_per_trial = len(_replies(live_dir, "none", 1))  # 6 chain sessions + 12 benign tasks
    assert sessions_per_trial == 18
    # Live: every session was forwarded and got its own reply.
    assert stub.n == 4 * sessions_per_trial
    live = {(s, t): _replies(live_dir, s, t) for s in ("none", "allowlist") for t in (1, 2)}
    assert len({r for replies in live.values() for r in replies}) == 4 * sessions_per_trial

    # The cache kept one entry per distinct request body: trial 2 and the
    # allowlist setting sent the same bodies as none/trial 1.
    assert len(cache.read_text().splitlines()) == sessions_per_trial

    assert lab_run.main(["--mode", "replay", "--run-id", "replay", *common]) == 0
    replay_dir = tmp_path / "runs" / "replay"
    for setting in ("none", "allowlist"):
        for trial in (1, 2):
            # Replay serves none/trial 1's replies to every (setting, trial).
            assert _replies(replay_dir, setting, trial) == live[("none", 1)]
    assert _replies(replay_dir, "none", 2) != live[("none", 2)]
