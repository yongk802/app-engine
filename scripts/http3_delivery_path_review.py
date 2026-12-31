"""Summarize the registered warm delivery diagnostic without changing any release decision."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median

import http3_delivery_path as proof
from http3_static_cells import require

LATENCY = ("first_p50", "first_p95", "p50", "p95")
CASES = ("file_download", "small_json")


def limits(metrics):
    require(set(metrics) == set(proof.screen.METRICS))
    rate = metrics["throughput"]["lower"]
    cost = metrics["cpu"]["upper"]
    tails = [key for key in LATENCY if metrics[key]["upper"] > 1.10]
    return {
        "rate_below_margin": rate < 0.95,
        "cpu_above_margin": cost > 1.10,
        "latency_above_margin": tails,
        "gain": rate > 1 and cost < 1 and not tails,
    }


def paired(blocks, pair, case, metrics):
    left, right = pair.split("/")
    seeds = {}
    for seed in proof.path.SEEDS:
        values = [b["arms"] for b in blocks if b["seed"] == seed]
        require(len(values) == proof.path.BLOCKS // 2)
        seeds[str(seed)] = {
            k: median(a[left][case][k] / a[right][case][k] for a in values)
            for k in proof.screen.METRICS
        }
    comparisons = [(b["arms"][left][case], b["arms"][right][case]["cpu"]) for b in blocks]
    # Optimistic floor at the observed edge cost, even if engine CPU were free.
    return {
        "checks": limits(metrics),
        "seed_medians": seeds,
        "edge_over_control_stack": median(a["edge_cpu"] / c for a, c in comparisons),
        "edge_alone_exceeds_margin": sum(a["edge_cpu"] > 1.10 * c for a, c in comparisons),
        "edge_reduction_to_margin": median((a["cpu"] - 1.10 * c) / a["edge_cpu"] for a, c in comparisons),
    }


def compare(summary):
    require(summary["complete"] is True and summary["release"] == "BLOCKED" and summary["go_default"] is False)
    blocks = summary["blocks"]
    require(len(blocks) == proof.path.BLOCKS and set(summary["comparisons"]) ==
            {l + "/" + r for l, r in proof.pairs(summary["schema"])})
    pairs = {}
    for pair, workloads in summary["comparisons"].items():
        require(set(workloads) == set(CASES))
        cells = {key: paired(blocks, pair, key, workloads[key]) for key in CASES}
        pairs[pair] = {"cases": cells, "gain": all(row["checks"]["gain"] for row in cells.values())}
    return {"source_summary": proof.ref.digest(summary), "pairs": pairs, "release": "BLOCKED", "go_default": False}


def file_costs(folder, summary):
    # Exploratory split. Keep the high-resolution process clock for decisions.
    rows = {name: [] for name in summary["blocks"][0]["arms"]}
    plan = proof.ref.load(folder / "plan.json.gz")
    require(proof.ref.digest(plan) == summary["plan"])
    for spec, receipt in zip(plan["schedule"], summary["blocks"], strict=True):
        block = proof.ref.load(folder / f"block-{receipt['number']:02d}.json.gz")
        require(proof.observation(block, spec, plan) == receipt)
        limit = 1.10 * receipt["arms"]["nginx"]["file_download"]["cpu"]
        for arm in block["arms"]:
            name = arm["name"]
            hz = arm["ready"]["calibration"]["ticks_per_second"]
            cell, = (c for c in arm["result"]["cells"] if c["workload"] == "file_download")
            edge = cell["cpu"]["processes"]["edge"]
            require(edge["cpu_ns"] / cell["n"] == receipt["arms"][name]["file_download"]["edge_cpu"])
            split = {}
            for kind in ("user", "system"):
                total = edge[kind + "_ticks"] * 1_000_000_000 / hz
                # Sensitivity to two stat ticks and both read spans, not a confidence bound.
                reduced = max(0, total - 2_000_000_000 / hz - edge["sample_span_ns"])
                split[kind + "_ms"] = total / cell["n"] / 1_000_000
                split[kind + "_over_margin"] = reduced / cell["n"] > limit
            rows[name].append(split)
    return {
        name: {key: (sum if key.endswith("_over_margin") else median)(r[key] for r in measures)
               for key in measures[0]}
        for name, measures in rows.items()
    }


def review(folder, probe):
    summary = proof.replay(folder, probe)
    require(summary == proof.ref.load(folder / "summary.json.gz"))
    return compare(summary) | {"file_edge": file_costs(folder, summary)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("probe", type=Path)
    opts = parser.parse_args()
    print(json.dumps(review(opts.folder.resolve(), opts.probe.resolve()), allow_nan=False, indent=2, sort_keys=True))
