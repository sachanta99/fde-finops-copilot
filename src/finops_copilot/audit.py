"""Append-only, hash-chained audit log.

Each event stores sha256(previous hash + canonical JSON of the event). Editing, deleting or
reordering any past event breaks the chain, and `verify` reports the first broken sequence.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime
from typing import Any

from .store import Store

GENESIS = "0" * 64
_lock = threading.Lock()


def _digest(prev: str, seq: int, ts: str, run_id: str | None, event: str, payload: str) -> str:
    body = json.dumps([seq, ts, run_id, event, payload], separators=(",", ":"))
    return hashlib.sha256((prev + body).encode()).hexdigest()


def append(store: Store, event: str, run_id: str | None = None, **payload: Any) -> int:
    with _lock:
        last = store.query("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1")
        seq = last[0]["seq"] + 1 if last else 1
        prev = last[0]["hash"] if last else GENESIS
        ts = datetime.now(UTC).isoformat(timespec="microseconds")
        body = json.dumps(payload, default=str, sort_keys=True)
        h = _digest(prev, seq, ts, run_id, event, body)
        store.execute(
            "INSERT INTO audit_log VALUES (?, ?, ?, ?, ?, ?, ?)", [seq, ts, run_id, event, body, prev, h]
        )
        return seq


def verify(store: Store) -> dict[str, Any]:
    rows = store.query("SELECT seq, ts, run_id, event, payload, prev_hash, hash FROM audit_log ORDER BY seq")
    prev = GENESIS
    for i, r in enumerate(rows, start=1):
        expected = _digest(prev, r["seq"], r["ts"], r["run_id"], r["event"], r["payload"])
        if r["seq"] != i or r["prev_hash"] != prev or r["hash"] != expected:
            return {"ok": False, "events": len(rows), "broken_at": r["seq"]}
        prev = r["hash"]
    return {"ok": True, "events": len(rows), "broken_at": None, "head": prev}


def events(store: Store, run_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    where, params = ("WHERE run_id = ?", [run_id]) if run_id else ("", [])
    rows = store.query(
        f"SELECT seq, ts, run_id, event, payload, hash FROM audit_log {where} ORDER BY seq DESC LIMIT {int(limit)}",
        params,
    )
    for r in rows:
        r["payload"] = json.loads(r["payload"])
    return rows
