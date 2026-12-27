#!/usr/bin/env python3
"""Replay intentional H2 failures and the separate kernel timing tests."""
import argparse
import json
from pathlib import Path

import summarize_http3_private_tcp as matched
from http3_dispatch_analysis import require
from summarize_http3_dispatch import buffers, eager, joint
from summarize_http3_private_tcp import read

PAUSE_REVISION = "f35a0998eaa0ffac1640d54f16f459319651b69d"
SCAN_REVISION = "4536fe0abced86cc5f177edd1796afa3dee524a3"
RETRY_REVISION = "a084644eb6d98229528ff08540b944bb367ad294"
HELD = {
    "timeout-before": "6835ef928f439245bc021b578e891813504054487cd2cb680639e28eaa2b8add",
    "timeout-after": "2bacb9a6cec9398b1a49e7cb61decb4f81ad6c0dc0253ee7369bb9fce8ce4d7d",
}


def hashes(path):
    require(all(f.is_file() and not f.is_symlink() for f in path.iterdir()), "expected regular receipts")
    return {f.name: joint.digest(f) for f in path.iterdir()}


def failure(path):
    run = read(path/"run.json")
    build = read(path/"queue-build.json")
    failure = run["provider_phase_windows"]["pressure-h2"]
    require(run["fixture_sha256"] == HELD[path.name] and run["dispatch"]["placement"] == "private-control"
            and run["environment"]["declared_vm"]["LAB_REVISION"] == PAUSE_REVISION
            and eager.build_ok(run, build), "unexpected failure fixture or executable")
    require(run["status"] == "incomplete" and read(path/"guest.json")["status"] == 1
            and run["failure_type"] == "RuntimeError" and failure["client_exit"] == 1
            and failure["observer_failure"] == "SampleTimeout" and failure["missing_sources"] == ["app"]
            and "sustained" not in run["provider_phase_windows"] and "clock_stop" not in run["dispatch"]
            and run["release"]["child_exited"] and not run["release"]["active_launches"], "failure path changed")
    probe, = buffers.load_prefixed(path, "pressure-h2")
    require(probe["polls"] == 1 and probe["cancel_stage"] == "poll_deadline" and probe["protocol"] == 2
            and probe["probe"] == "resource-pressure-h2" and "outcome" not in probe
            and "cancel_observed_ms" not in probe and "verified_upload_bytes" not in probe, "expected a failed poll")
    start, stop = probe["client_cancel_ns"], probe["poll_finished_ns"]
    (protocol, edge), = read(path/"edge-cancel.json")
    (lane, attempt, app, events, cancelled), = read(path/"app-cancel.json")
    require(protocol == lane == 2 and attempt == 0 and cancelled and events == 1 and start <= edge <= stop
            and start <= app and stop - start >= 2_000_000_000, "invalid partial cancellation trace")
    rows = [r for r in buffers.load_prefixed(path, "pressure-h2-resources") if r["observer_ns"] > start]
    counts = {sum(s["receive_queue_bytes"] for s in r["socket_memory"]["managed_app:app"]) for r in rows}
    pending, = counts
    ticks = [r["roles"]["app"][0]["cpu_ticks"] for r in rows]
    return {
        "client_failure": probe["cancel_stage"], "observer_missing": failure["missing_sources"],
        "app_cpu_delta_ticks": ticks[-1]-ticks[0], "unread_bytes": pending,
        "app_states": sorted({r["activity"]["app"][0] for r in rows}),
        "same_single_pending_poll": len(rows) > 1 and pending == 286 and len(set(ticks)) == 1,
        "scans": len(rows), "fixture_sha256": run["fixture_sha256"], "build": build,
        "terminal_before_deadline": app-start < 2_000_000_000, "terminal_before_poll_failure": app < stop,
        "edge_ms": (edge-start)/1e6, "producer_ms": (app-start)/1e6, "poll_end_ms": (stop-start)/1e6,
        "raw_file_sha256": hashes(path), "lease_cleanup": run["release"],
    }


def nonempty(observation):
    incoming, = observation["public_tcp:edge"]
    outgoing, = observation["public_tcp:client"]
    datagram, = observation["public_udp:edge"]
    return (incoming["receive_queue_bytes"] > 0 and outgoing["transmit_unsent_bytes"] > 0
            and datagram["receive_allocated_bytes"] > 0
            and incoming["receive_queue_bytes"] + outgoing["transmit_unsent_bytes"] == 16384)


def interrupted(path):
    run = read(path/"run.json")
    build = read(path/"queue-build.json")
    guest = read(path/"guest.json")
    phase = run["provider_phase_windows"]["sustained"]
    duration = (phase["end_ns"] - phase["start_ns"]) / 1e9
    rows = buffers.load_prefixed(path, "sustained-joint")
    require(run["status"] == "incomplete" and guest["status"] == 1 and run["failure_type"] == "ValueError"
            and phase["observer_failure"] == "ValueError" and phase["client_exit"] == -9
            and guest["frames"][-1] == ["verify_http3_resource_policy.py", "379"]
            and "clock_stop" not in run["dispatch"] and rows[-1]["elapsed_s"] < duration < 300
            and run["release"]["child_exited"] and run["release"]["active_launches"] == 0
            and run["environment"]["declared_vm"]["LAB_REVISION"] == SCAN_REVISION
            and nonempty(run["direct_scan_calibration"]) and eager.build_ok(run, build), "changed incomplete trial")
    return {"status": run["status"], "guest": guest, "build": build, "phase": phase, "seconds": duration,
            "partial_fences": len(rows), "source_unknown": True, "release": run["release"], "raw_file_sha256": hashes(path)}


def diagnostic(path, *, full, revision):
    row = matched.replay(path, enabled=True, count=0, full=full, revision=revision)
    require(nonempty(row["direct_scan_calibration"]), "empty or incomplete ss calibration")
    require(row["settings"]["timing_header"] and row["settings"]["placement"] == "private",
            "missing enabled placement")
    require(read(path/"run.json")["joint"] == {
        "version": 1, "sustained_interval_s": 0.487, "pressure_interval_s": 0.041, "remaining_endpoints": 0,
    }, "sampling contract changed")
    return row


def reader_change(before, after):
    # The enrolled joint module also holds the producer endpoint, which
    # is unchanged. Bind both versions of its reader and all other helpers.
    old = "6ad6df31410275088fd6640d0d766fafd5ec73b027f3e3c18f7f08e2d75f1de8"
    new = "25336676229be91fcc62f04e73f04c553dcfcb8831ba4b3d75ca9ebac2242334"
    return before["joint_probe.py"] == old and after == {**before, "joint_probe.py": new}


def compare(root):
    expected = {"direct-smoke", "direct-incomplete", "retry-smoke", "retry-long", *HELD}
    require({p.name for p in root.iterdir()} == expected, "unexpected diagnostic")
    previous = root.with_name(root.name.removesuffix("-diagnostics") + ".json")
    original = read(previous)
    controls = {k: failure(root/k) for k in HELD}
    require(all(row["same_single_pending_poll"] for row in controls.values())
            and controls["timeout-before"]["build"] == controls["timeout-after"]["build"]
            and controls["timeout-after"]["terminal_before_deadline"]
            and not controls["timeout-before"]["terminal_before_deadline"], "ambiguous pause order")
    pilot = diagnostic(root/"direct-smoke", full=False, revision=SCAN_REVISION)
    stopped = interrupted(root/"direct-incomplete")
    smoke = diagnostic(root/"retry-smoke", full=False, revision=RETRY_REVISION)
    long = diagnostic(root/"retry-long", full=True, revision=RETRY_REVISION)
    trials = original["trials"]
    reference = trials["on-1"]
    original_ms = [trials[k]["joint"]["sustained"]["median_bracket_ms"] for k in ("on-1", "on-2")]
    require(pilot["build"] == stopped["build"] and all(
        not r["failed_checks"] and r["joint"]["sustained"]["median_bracket_ms"] < min(original_ms)
        for r in (pilot, smoke)), "no shorter validated bracket")
    require(smoke["build"] == long["build"] and long["workload"] == reference["workload"]
            and matched.dispatch.environment(long) == matched.dispatch.environment(reference)
            and pilot["credit_fixture_sha256"] == smoke["credit_fixture_sha256"] == long["credit_fixture_sha256"]
            and reader_change(reference["credit_fixture_sha256"], long["credit_fixture_sha256"])
            and all(pilot[k] == smoke[k] == long[k] == reference[k] for k in (
                "isolation", "certificate", "fixture_sha256",
            )), "mismatched diagnostic runs")
    return {
        "separate_diagnostic": True, "matched_summary_sha256": joint.digest(previous),
        "matched_experiment": original["experiment"], "matched_bracket_ms": original_ms,
        "pause_controls": controls, "initial_check": pilot, "initial_failure": stopped,
        "kernel_check": smoke, "kernel_sustained": long, "release": "BLOCKED",
        "diagnostic": "FAIL" if long["failed_checks"] else "PASS",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    report = compare(args.root)
    print(json.dumps(report, sort_keys=True, indent=2))
    raise SystemExit(0 if report["diagnostic"] == "PASS" else 1)
