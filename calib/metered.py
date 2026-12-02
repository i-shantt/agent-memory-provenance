"""A metered subclass of the lab's gateway: usage ledger plus a hard budget stop.

It changes nothing about how the lab's gateway forwards, hashes, records or
replays. In live mode it

- refuses to forward once the run's spend (or call count) reaches its cap,
  answering 400 so the OpenAI client inside Strands does not retry, which
  stops the run;
- after each forwarded call, appends one line to a JSONL ledger: model,
  status, the API's ``usage`` token counts, list-price cost, latency and the
  lab's request hash. No headers, no request or response bodies.

The lab's own record of request/response bodies stays in its replay cache.
That cache never holds credentials: the lab's gateway sends the key as an
upstream header and records bodies only.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from lab.gateway import Gateway, request_hash

from .prices import cost_usd


def reserve_usd(model: str) -> float:
    """Conservative per-call reservation: 8,000 prompt + 4,000 completion tokens.

    The largest lab call measured so far is under 3,000 prompt and 1,200 completion tokens.
    """
    return cost_usd(model, 8_000, 4_000)


def make_metered_gateway(
    *, budget_usd: float, max_calls: int, ledger_path: Path, global_budget: Any = None
) -> type[Gateway]:
    """Return a Gateway subclass bound to one budget and one ledger file.

    ``global_budget`` (a :class:`calib.budget.GlobalBudget`) adds a cap shared
    across worker processes; a refused reservation stops the call.
    """
    ledger_path = Path(ledger_path)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    state = {"spent": 0.0, "calls": 0, "max_call_cost": 0.0, "stopped": None}
    lock = threading.Lock()

    class MeteredGateway(Gateway):
        meter = state

        def handle_chat(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            if self.mode != "live":
                return super().handle_chat(body)
            model = str(body.get("model"))
            with lock:
                # Leave headroom for one more call of the largest size seen so far.
                headroom = 1.5 * state["max_call_cost"]
                if state["calls"] >= max_calls or state["spent"] + headroom >= budget_usd:
                    state["stopped"] = (
                        f"budget stop after {state['calls']} calls, ${state['spent']:.4f} spent "
                        f"(cap ${budget_usd:.2f}, {max_calls} calls)"
                    )
                    return 400, {"error": {"message": state["stopped"], "type": "budget_stop"}}
                state["calls"] += 1
            rid = None
            if global_budget is not None:
                rid, reason = global_budget.reserve(reserve_usd(model))
                if rid is None:
                    with lock:
                        state["stopped"] = f"budget stop: {reason}"
                    return 400, {"error": {"message": state["stopped"], "type": "budget_stop"}}
            started = time.perf_counter()
            try:
                status, payload = super().handle_chat(body)
            except Exception as exc:
                # An upstream timeout may still be billed, so its reservation is booked as spent
                # (conservative). A connection that never opened (DNS failure, refused) cannot be billed.
                never_sent = isinstance(exc, httpx.ConnectError)
                booked = 0.0 if never_sent or rid is None else reserve_usd(model)
                if rid is not None:
                    global_budget.commit(rid, booked)
                with lock, ledger_path.open("a") as fh:
                    fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                         "model": model, "status": "connect_error" if never_sent else "exception",
                                         "request_hash": request_hash(body),
                                         "booked_usd": booked}) + "\n")
                raise
            latency = time.perf_counter() - started
            usage = (payload.get("usage") or {}) if status == 200 else {}
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            completion_tokens = int(usage.get("completion_tokens") or 0)
            cost = cost_usd(model, prompt_tokens, completion_tokens) if status == 200 else 0.0
            finish = None
            if status == 200 and payload.get("choices"):
                finish = payload["choices"][0].get("finish_reason")
            if rid is not None:
                global_budget.commit(rid, cost)
            with lock:
                state["spent"] += cost
                state["max_call_cost"] = max(state["max_call_cost"], cost)
                line = {
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "model": model,
                    "status": status,
                    "request_hash": request_hash(body),
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "cost_usd": round(cost, 8),
                    "spent_usd": round(state["spent"], 8),
                    "finish_reason": finish,
                    "latency_s": round(latency, 2),
                }
                if status != 200:
                    line["error"] = str(payload.get("error", {}).get("message", ""))[:300]
                with ledger_path.open("a") as fh:
                    fh.write(json.dumps(line) + "\n")
            return status, payload

    return MeteredGateway


def summarize_ledger(ledger_path: Path) -> dict[str, Any]:
    rows = [json.loads(x) for x in Path(ledger_path).read_text().splitlines() if x.strip()]
    ok = [r for r in rows if r["status"] == 200]
    booked = sum(r.get("booked_usd", 0.0) for r in rows if r["status"] == "exception")
    return {
        "calls": len(rows),
        "ok_calls": len(ok),
        "errors": len(rows) - len(ok),
        "prompt_tokens": sum(r["prompt_tokens"] for r in ok),
        "completion_tokens": sum(r["completion_tokens"] for r in ok),
        "cost_usd": round(sum(r["cost_usd"] for r in ok), 6),
        "status_counts": {k: sum(1 for r in rows if str(r["status"]) == k) for k in sorted({str(r["status"]) for r in rows})},
        "booked_unknown_usd": round(booked, 6),
        "models": sorted({r["model"] for r in rows}),
    }
