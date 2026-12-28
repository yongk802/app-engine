"""Compare CPU spent publishing identical private lab queue transitions."""
import argparse
import hashlib
import io
import json
import platform
import tempfile
import time
from pathlib import Path

import observe_engine
import queue_changes as q

TAGS = [(i+1).to_bytes(16, "little") for i in range(16)]


def engine(table, n):
    staging = observe_engine.Staging(io.StringIO())
    staging.changes = table
    occupied = dict.fromkeys(q.ENGINE[:6], 0) | {"browser_bio_input": 16384, "browser_tls_total": 16384}
    empty = dict.fromkeys(occupied, 0)
    for i in range(n):
        tag = TAGS[i % len(TAGS)]
        staging.update(tag, occupied)
        staging.update(tag, occupied)
        staging.update(tag, empty)
        staging.update(tag, empty)
    q.check(staging.version == 4*n and not staging.live, "engine did not drain")


def managed(table, n):
    for _ in range(n):
        table.managed(q.MANAGED[0], 0, 8192, 8192, 8192)
        table.managed(q.MANAGED[0], 8192, 0, 0, 0)


def app(table, n):
    for version, tag in enumerate(TAGS, 1):
        table.app("open", tag, 0, 0, version)
    for i in range(n):
        tag = TAGS[i % len(TAGS)]
        table.app("move", tag, 32768, 0, version+1)
        table.app("move", tag, 0, 0, version+2)
        version += 2
    for end, tag in enumerate(TAGS, version+1):
        table.app("close", tag, 0, 0, end)


def trial(*, fast, cycles):
    costs = {}
    with tempfile.TemporaryDirectory() as root, q.Table(Path(root).resolve(), create=True, fast=fast) as table:
        for run in (engine, managed, app):
            started = time.process_time_ns()
            run(table, cycles)
            costs[run.__name__] = time.process_time_ns() - started
        state = q.describe(table.capture())
    changes = sum(row[2] for row in state["gauges"])
    q.check(changes == 8*cycles and state["steps"] == changes+2*len(TAGS) and not state["slots"]
            and all(a == b == 0 and inc == dec for a, b, _, inc, dec, *_ in state["gauges"]), "incomplete profile")
    return {"fast": fast, "cpu_ns": costs, "steps": state["steps"], "changes": changes, "peak": state["peak"],
            "state_sha256": hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()}


def compare(cycles, pairs, original_only):
    q.check(1 <= pairs <= 20 and 1 <= cycles <= 100_000, "invalid workload")
    rows = []
    for index in range(pairs):
        order = (False,) if original_only else (bool(index % 2), not bool(index % 2))
        for fast in order:
            rows.append(trial(fast=fast, cycles=cycles))
    q.check(len({row["state_sha256"] for row in rows}) == 1, "publication mismatch")
    return {"python": platform.python_version(), "arch": platform.machine(), "system": platform.system(),
            "cycles": cycles, "pairs": pairs, "trials": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=20_000)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--original-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(compare(args.cycles, args.pairs, args.original_only), sort_keys=True, indent=2))
