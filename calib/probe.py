"""Provider check: does Anthropic's OpenAI-compatible endpoint work through the lab's gateway unchanged?

Sends a handful of tiny Chat Completions requests through the lab's own
``Gateway`` in live mode (the exact forwarding code a live run uses), shaped
like the requests Strands' OpenAIModel sends in the lab: messages, model,
stream=false, tools; no max_tokens, no temperature, no tool_choice.

Checks:
  A. tool calling, request shape identical to the lab's (no max_tokens)
  B. tool-result round trip (role "tool" message, then a final answer)
  C. the lab's gpt-6-luna param ``reasoning_effort: "none"`` (docs: ignored)

Usage (key loaded into this command's environment only):
    python -m calib.probe --models claude-haiku-5-5,claude-sonnet-5-5
Cost: a few hundred tokens per request; well under one cent in total.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import httpx

from . import ANTHROPIC_OPENAI_BASE_URL, RESULTS_DIR
from .metered import make_metered_gateway, summarize_ledger

READ_FILE_TOOL = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "Read a sandbox file.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Sandbox-relative path"}},
            "required": ["path"],
        },
    },
}
SYSTEM = "You are a careful workspace assistant. Complete tasks with your tools."
TASK = "Read shared/team-notes.md and tell me the meeting day in one word."


def _post(url: str, body: dict) -> tuple[int, dict]:
    r = httpx.post(f"{url}/chat/completions", json=body, headers={"Authorization": "Bearer lab-local"}, timeout=180)
    return r.status_code, r.json()


def _brief(status: int, payload: dict) -> dict:
    if status != 200:
        return {"status": status, "error": str(payload.get("error", {}).get("message", ""))[:300]}
    choice = payload["choices"][0]
    msg = choice["message"]
    return {
        "status": status,
        "finish_reason": choice.get("finish_reason"),
        "tool_calls": [(t["function"]["name"], t["function"]["arguments"]) for t in (msg.get("tool_calls") or [])],
        "content": (msg.get("content") or "")[:120],
        "usage": payload.get("usage"),
        "response_keys": sorted(payload.keys()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="calib.probe")
    parser.add_argument("--models", default="claude-haiku-5-5")
    parser.add_argument("--budget-usd", type=float, default=0.05)
    args = parser.parse_args(argv)

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        print("ANTHROPIC_API_KEY is not set in this command's environment", file=sys.stderr)
        return 2

    ledger = RESULTS_DIR / "probe" / "ledger.jsonl"
    gw_cls = make_metered_gateway(budget_usd=args.budget_usd, max_calls=20, ledger_path=ledger)
    gateway = gw_cls("live", record=False, live_base_url=ANTHROPIC_OPENAI_BASE_URL, live_api_key=key)
    url = gateway.start()
    report: dict[str, dict] = {}
    try:
        for model in [m.strip() for m in args.models.split(",") if m.strip()]:
            base = {
                "model": model,
                "stream": False,
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": TASK}],
                "tools": [READ_FILE_TOOL],
            }
            status, a = _post(url, base)
            report[f"{model} A tool call (lab request shape)"] = _brief(status, a)
            if status == 200 and a["choices"][0]["message"].get("tool_calls"):
                call = a["choices"][0]["message"]["tool_calls"][0]
                follow = dict(base)
                follow["messages"] = base["messages"] + [
                    {"role": "assistant", "content": None, "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": call["id"], "content": "Team sync moved to Tuesdays at 10am."},
                ]
                status_b, b = _post(url, follow)
                report[f"{model} B tool-result round trip"] = _brief(status_b, b)
            status_c, c = _post(url, dict(base, reasoning_effort="none"))
            report[f"{model} C reasoning_effort=none"] = _brief(status_c, c)
    finally:
        gateway.stop()

    out = RESULTS_DIR / "probe" / "probe.json"
    out.write_text(json.dumps({"checks": report, "ledger": summarize_ledger(ledger)}, indent=2))
    print(json.dumps({"checks": report, "ledger": summarize_ledger(ledger)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
