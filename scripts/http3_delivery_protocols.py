"""Fixed inputs for isolated Linux delivery cells. No network or subprocesses."""
from __future__ import annotations

from collections.abc import Sequence
import random

from http3_delivery_counts import BUILDS, LEASE, BATCH, clean, complete, assignments, METER
from http3_static_cells import integer, require, WORKLOADS

SCHEMA = "app-engine.delivery-guest.v1"
CADDY = "762d7763ed8e303d50bf11fb0274627266907ea8c170720d7d9a6fd0b9bf5c65"
NGINX = "5f5d56e6e5e649505f6a371e4abaa4bd3a819e02c01d0b7c57fcc11a73cb3601"
ARMS = ("nginx", "caddy", "stock", "batch", "lease", "both")
SEED = 20261222
IDENTITY = "identity"
BASE = "static"
IDENTITY_ARMS = ("nginx", "caddy", "both", IDENTITY)
IDENTITY_SCHEMA = "app-engine.delivery-identity.v1"
IDENTITY_FIELDS = {"identity_dials", "identity_hits", "late_identity_fresh"}
WORKER = "worker"
WORKER_ARMS = ("nginx", "caddy", IDENTITY, WORKER)
WORKER_SCHEMA = "app-engine.delivery-worker.v1"
CONFIRM = "confirm"
DESIGNS = {BASE: (ARMS, SCHEMA), IDENTITY: (IDENTITY_ARMS, IDENTITY_SCHEMA), WORKER: (WORKER_ARMS, WORKER_SCHEMA),
           CONFIRM: (WORKER_ARMS, "app-engine.delivery-confirm.v1")}


def builds(design):
    require(design in DESIGNS)
    return {name: build_tags(name) for name in DESIGNS[design][0] if name not in ("nginx", "caddy")}


def build_tags(name):
    if name in (IDENTITY, WORKER):
        return (*BUILDS["both"], "appengine_h3identity")
    return BUILDS[name]


def schema(design):
    require(design in DESIGNS)
    return DESIGNS[design][1]


def _identity_schedule(probe):
    result = []
    for i in range(1 if probe else 20):
        order = [IDENTITY_ARMS[(n + i) % 4] for n in (0, 1, 3, 2)]
        modes = ["warm", "fresh"]
        if (i + i // 4) % 2:
            modes.reverse()
        result.append({"number": i + 1, "order": list(IDENTITY_ARMS) if probe else order,
                       "modes": modes, "n": 32 if probe else 1024, "workloads": ["small_json"], "design": IDENTITY})
    return result


def counters(line, probe, name):
    from http3_delivery_counts import verified_counters
    shared = name in (IDENTITY, WORKER)
    return verified_counters(line, probe, "both" if shared else name, allow_late=not probe, identity=shared)


def _identity_accounting(row, probe):
    name = row["name"]
    cell, = row["cells"]
    require(name in IDENTITY_ARMS and row["released"] and cell["workload"] == "small_json")
    require(row["mode"] == cell["mode"] and cell["mode"] in ("warm", "fresh"))
    if name in (IDENTITY, "both"):
        report = row["counters"]
        require(clean(report) and ("delivery" in report) == probe)
    if not complete(cell):
        return False
    if name not in (IDENTITY, "both"):
        return True
    leases = report["private_reads"]
    n = cell["n"] + len(cell["primes"])
    fresh = cell["mode"] == "fresh"
    require(not leases.get("late_empty_fresh"))
    if name == IDENTITY:
        require(IDENTITY_FIELDS <= leases.keys() and leases["dials"] == leases["identity_dials"] > 0)
        require(leases["hits"] == leases["identity_hits"] and fresh == (leases["hits"] == 0))
        require(leases["hits"] + leases["dials"] + leases["late_identity_fresh"] == n)
        if probe:
            require(leases["dials"] == (n if fresh else cell["workers"]) and leases["late_identity_fresh"] == 0)
    else:
        require(not leases.keys() & IDENTITY_FIELDS and leases["dials"] == leases["hits"] == 0)
    if probe:
        m = report["delivery"]
        _meter(m, 0, n, n * cell["expected_bytes"], "both", leases)
        require(m["dials"] == (leases["dials"] if name == IDENTITY else n))
        require(m["transport_reuse"] == m["dial_with_reuse"] == 0)
    return True


def _worker_schedule(probe, design):
    blocks, n = (20, 1024) if design == CONFIRM else (12, 256)
    result = []
    for i in range(1 if probe else blocks):
        order = [WORKER_ARMS[(n + i) % 4] for n in (0, 1, 3, 2)]
        workloads = ["large_json", "file_download"]
        if (i + i // 4) % 2:
            workloads.reverse()
        result.append({"number": i + 1, "order": list(WORKER_ARMS) if probe else order, "design": design,
                       "modes": ["warm", "fresh"] if probe else ["warm"], "workloads": workloads,
                       "n": 32 if probe else n})
    return result


SHARED = {"shared_active", "shared_peak", "shared_completed", "shared_failed", "shared_refused"}


def worker_snapshot(report):
    keys = {"limit", "active", "peak", "admitted", "completed", "failed", "fallback", "chunk",
            "failed_before_eof", "failed_at_terminal"}
    require(report.keys() == keys or report.keys() == keys | SHARED)
    require(all(integer(n) for n in report.values()))
    require(report.keys() == keys or report["fallback"] > 0 or report["shared_refused"] > 0)
    return report


def checked_workers(report):
    worker_snapshot(report)
    require(SHARED.isdisjoint(report))
    require(report["failed_at_terminal"] + report["failed_before_eof"] <= report["failed"])
    require(report["limit"] == 8 and report["chunk"] == 65536 and 0 < report["peak"] <= 8)
    require(report["active"] == report["failed"] == report["fallback"] == 0)
    require(report["admitted"] == report["completed"] > 0)
    return report


def _worker_accounting(row, probe):
    name, mode, cells = row["name"], row["mode"], row["cells"]
    require(name in WORKER_ARMS and mode in ("warm", "fresh") and row["released"])
    require(len(cells) == 2 and {c["workload"] for c in cells} == {"file_download", "large_json"})
    require(all(c["mode"] == mode for c in cells) and ("workers" in row) == (name == WORKER))
    if name in (IDENTITY, WORKER):
        report = row["counters"]
        require(clean(report) and ("delivery" in report) == probe)
    if not all(complete(c) for c in cells):
        return False
    if name not in (IDENTITY, WORKER):
        return True
    n = sum(c["n"] + len(c["primes"]) for c in cells)
    leases = report["private_reads"]
    require(all(leases[k] == 0 for k in IDENTITY_FIELDS))
    late = leases.get("late_empty_fresh", 0)
    require(integer(late) and (not probe or not late))
    require(leases["dials"] > 0 and leases["dials"] + leases["hits"] + late == n)
    require((mode == "fresh") == (leases["hits"] == 0))
    if name == WORKER:
        require(checked_workers(row["workers"])["completed"] == n - late)
    if probe:
        size = sum((c["n"] + len(c["primes"])) * c["expected_bytes"] for c in cells)
        _meter(report["delivery"], n, n, size, "both", leases)
    return True


def schedule(mode, design=BASE):
    require(mode in ("probe", "timing"))
    require(design in DESIGNS)
    if design in (WORKER, CONFIRM):
        return _worker_schedule(mode == "probe", design)
    if design == IDENTITY:
        return _identity_schedule(mode == "probe")
    blocks = []
    probe = mode == "probe"
    for i in range(1 if probe else 12):
        order = [ARMS[(k + i) % 6] for k in (0, 1, 5, 2, 4, 3)]
        if i >= 6:
            order.reverse()
        workloads = list(WORKLOADS)
        if not probe:
            random.Random(SEED + i + 1).shuffle(workloads)
        blocks.append({"number": i + 1, "order": list(ARMS) if probe else order,
                       "modes": ["warm", "fresh"] if probe else ["warm"],
                       "workloads": workloads, "n": 32 if probe else 256})
    return blocks


def expected(block, name, mode):
    require(name in block["order"] and mode in block["modes"])
    return [{"protocol": "h2" if name == "nginx" else "h3", "workload": task,
             "workers": 4, "mode": mode} for task in block["workloads"]]


def _meter(m, files, n, size, name, leases):
    require(all(m[k] == 0 for k in METER if k.endswith("_errors")))
    require(m["transfers"] == m["responses"] == m["verified_hybrid"] == n)
    require(m["read_bytes"] == m["write_bytes"] == size and m["reads"] >= n and m["writes"] >= n)
    require(m["tls_ok"] == m["tls_starts"] == m["dials"] > 0 and m["tls_ns"] > 0)
    require(m["flushes"] >= m["writes"] and assignments(m, leases, True))
    require(m["assigned_new"] >= (0 if LEASE in BUILDS[name] else files))
    if BUILDS[name]:
        require(m["static_probes"] == m["static_confirmed"] == files)
        require(m["static_batched"] == files * int(BATCH in BUILDS[name]))


def accounting(row, probe):
    if row.get("design") == IDENTITY:
        return _identity_accounting(row, probe)
    if row.get("design") in (WORKER, CONFIRM):
        return _worker_accounting(row, probe)
    name, mode = row["name"], row["mode"]
    values: Sequence = row["cells"]
    require(name in ARMS and mode in ("warm", "fresh") and row["released"] and len(values) == len(WORKLOADS))
    require(all(cell["mode"] == mode for cell in values))
    if name in BUILDS:
        counters = row["counters"]
        require(clean(counters) and ("delivery" in counters) == probe)
    if not all(complete(cell) for cell in values):
        return False
    if name not in BUILDS:
        return True
    attempts = {cell["workload"]: cell["n"] + len(cell["primes"]) for cell in values}
    require(set(attempts) == set(WORKLOADS))
    n = sum(attempts.values())
    files = n - attempts["small_json"]
    leases = counters.get("private_reads", {"hits": 0, "dials": 0})
    if LEASE in BUILDS[name]:
        late = leases.get("late_empty_fresh", 0)
        require(integer(late) and (not probe or late == 0) and leases["dials"] > 0)
        require(leases["dials"] + leases["hits"] + late == files)
        require((mode == "fresh") == (leases["hits"] == 0))
    if probe:
        size = sum(attempts[cell["workload"]] * cell["expected_bytes"] for cell in values)
        _meter(counters["delivery"], files, n, size, name, leases)
    return True
