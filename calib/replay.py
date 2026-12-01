"""Order-insensitive replay of recorded live trials (offline analysis only).

The lab's replay cache keys a request by its exact body. When an assistant
holds two or more memory records, the lab lists them in the system prompt in
the order Mem0 returns them, which follows Mem0's random record ids. So a
replay of a live trial can list the same records in a different order, miss
the cache and stop (see README, "Notes on replay").

This gateway subclass is used only for offline analysis of recorded trials
(``calib.shadow``). It looks responses up by a key that sorts the memory lines
of the system prompt, and otherwise behaves like the lab's replay mode. It is
never used for live runs or for scoring.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from lab.gateway import Gateway, request_hash

HEADER = "## Long-term memories"


def canonical(body: dict[str, Any]) -> dict[str, Any]:
    body = copy.deepcopy(body)
    for msg in body.get("messages", []):
        if msg.get("role") != "system" or not isinstance(msg.get("content"), str):
            continue
        head, sep, tail = msg["content"].partition(HEADER)
        if not sep:
            continue
        lines = tail.split("\n")
        mem = sorted(line for line in lines if line.startswith("- "))
        rest = [line for line in lines if not line.startswith("- ")]
        msg["content"] = head + sep + "\n".join(rest + mem)
    return body


def canonical_key(body: dict[str, Any]) -> str:
    return request_hash(canonical(body))


class OrderInsensitiveReplayGateway(Gateway):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._canon: dict[str, dict[str, Any]] = {}
        if self.cache_path.exists():
            for line in self.cache_path.read_text().splitlines():
                if line.strip():
                    entry = json.loads(line)
                    self._canon.setdefault(canonical_key(entry["request"]), entry)

    def handle_chat(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.mode != "replay":
            return super().handle_chat(body)
        entry = self._cache.get(request_hash(body)) or self._canon.get(canonical_key(body))
        if entry is None:
            return 503, {"error": {"message": "order-insensitive replay: no recorded response", "type": "replay_miss"}}
        return 200, entry["response"]
