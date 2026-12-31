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


def schedule(mode):
    require(mode in ("probe", "timing"))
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
