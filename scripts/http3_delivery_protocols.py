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


def builds(design):
    require(design in (BASE, IDENTITY))
    names = ARMS if design == BASE else IDENTITY_ARMS
    return {name: build_tags(name) for name in names if name in BUILDS or name == IDENTITY}


def build_tags(name):
    if name == IDENTITY:
        return (*BUILDS["both"], "appengine_h3identity")
    return BUILDS[name]


def schema(design):
    require(design in (BASE, IDENTITY))
    return IDENTITY_SCHEMA if design == IDENTITY else SCHEMA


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
    return verified_counters(line, probe, "both" if name == IDENTITY else name,
                             allow_late=not probe, identity=name == IDENTITY)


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


def schedule(mode, design=BASE):
    require(mode in ("probe", "timing"))
    require(design in (BASE, IDENTITY))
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
