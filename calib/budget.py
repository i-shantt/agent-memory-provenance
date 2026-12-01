"""A spend cap shared by every worker process of a campaign.

State lives in one JSON file guarded by an exclusive ``fcntl`` lock. Before
each upstream call a worker reserves a conservative amount. If the reservation
would take total spend (spent plus outstanding reservations) past the total
cap or the scope's cap, it is refused and the call is not made. After the call
the reservation is replaced by the call's actual list-price cost.

Reservations held by processes that have died are dropped on the next access,
so a crash cannot lock up the budget.
"""

from __future__ import annotations

import fcntl
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class GlobalBudget:
    def __init__(self, path: Path, *, cap_total: float, scope: str, scope_cap: float) -> None:
        self.path = Path(path)
        self.scope = scope
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._state() as state:
            if state.get("cap_total") is None:
                state["cap_total"] = cap_total
            elif abs(state["cap_total"] - cap_total) > 1e-9:
                raise ValueError(f"budget file cap is ${state['cap_total']}, not ${cap_total}; refusing to change it")
            sc = state["scopes"].setdefault(scope, {"cap": scope_cap, "spent": 0.0, "calls": 0})
            sc["cap"] = scope_cap

    @contextmanager
    def _state(self):
        lock = self.path.with_suffix(".lock")
        with lock.open("a") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            try:
                state: dict[str, Any] = (
                    json.loads(self.path.read_text())
                    if self.path.exists()
                    else {"cap_total": None, "spent_total": 0.0, "scopes": {}, "reservations": {}}
                )
                state["reservations"] = {
                    k: v for k, v in state["reservations"].items() if _alive(int(v["pid"]))
                }
                yield state
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(state, indent=2))
                tmp.replace(self.path)
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

    def reserve(self, usd: float) -> tuple[str | None, str]:
        """Return (reservation id, "") or (None, reason) when the cap would be passed."""
        with self._state() as state:
            held = sum(r["usd"] for r in state["reservations"].values())
            held_scope = sum(r["usd"] for r in state["reservations"].values() if r["scope"] == self.scope)
            sc = state["scopes"][self.scope]
            if state["spent_total"] + held + usd > state["cap_total"]:
                return None, (
                    f"total cap: spent ${state['spent_total']:.4f} + reserved ${held:.4f} + ${usd:.4f} "
                    f"> ${state['cap_total']:.2f}"
                )
            if sc["spent"] + held_scope + usd > sc["cap"]:
                return None, f"scope {self.scope} cap: spent ${sc['spent']:.4f} + reserved ${held_scope:.4f} > ${sc['cap']:.2f}"
            rid = uuid.uuid4().hex
            state["reservations"][rid] = {"pid": os.getpid(), "scope": self.scope, "usd": usd}
            return rid, ""

    def commit(self, rid: str, actual_usd: float) -> None:
        with self._state() as state:
            state["reservations"].pop(rid, None)
            state["spent_total"] += actual_usd
            sc = state["scopes"][self.scope]
            sc["spent"] += actual_usd
            sc["calls"] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._state() as state:
            return json.loads(json.dumps(state))
