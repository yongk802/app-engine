"""Replay the managed credit experiment directly from its private lab traces.

A measured response ceiling, an edge reservation and an externally enforced
provider bound have different scopes. This receipt never certifies arbitrary
applications, the public send path, deployment or the full P04 gate.
"""
import argparse
import hashlib
import itertools
import json
from collections import Counter
from pathlib import Path

import summarize_http3_live_buffers as buffers
import summarize_http3_resource_policy as policy

CHUNK = 16 << 10
WINDOW = 2 * CHUNK
SLOTS = 64
SIDES = ("browser_backhaul:edge", "browser_backhaul:engine", "managed_app:engine", "managed_app:app")
ROLES = {"app", "edge", "engine", "nginx", "sum"}
WIRE = sum(65536 + len(f'data: {{"index": {i}, "payload": ""}}\n\n') for i in range(200))
LANES = {"h3": "owner", "h2": "player"}
DIRECTIONS = {"client_to_server", "server_to_client"}
PRESSURE = {"pressure-h2", "pressure-h3", "pressure-aggregate", "sustained"}


def steady(row):
    first, last = row["producer_first"], row["producer_last"]
    return (
        first["state"] == last["state"] == "streaming"
        and 0 < first["sent"] == last["sent"]
        and 0 < first["outstanding"] == last["outstanding"] <= first["peak"] <= last["peak"] <= WINDOW
        and 0 < first["waits"] <= last["waits"]
        and 0 < row["upload_first_bytes"] == row["upload_last_bytes"] < 6 << 20
        and row["outcome"] == "ok" and row["peer_ok"] and row["recovery_ok"]
        and 0 < row["peer_ms"] < row["paused_ms"] and row["paused_ms"] >= 750
    )


def duplex_ok(rows):
    expected = {(protocol, action) for protocol in (2, 3) for action in ("cancel", "resume")}
    if len(rows) != 4 or {(row["protocol"], row["action"]) for row in rows} != expected:
        return False
    for row in rows:
        if not steady(row):
            return False
        if row["action"] == "cancel":
            if not (0 < row.get("upload_cancel_ms", 0) and 0 < row.get("download_cancel_ms", 0)):
                return False
        elif row.get("verified_upload_bytes") != 6 << 20 or row.get("verified_sse_wire_bytes") != WIRE:
            return False
    return True


def paused(row):
    first, last = row["producer_first"], row["producer_last"]
    return (
        row["outcome"] == "ok" and row["offered_events"] == 200 and row["event_bytes"] == 65536
        and row["client_download_bytes_read"] == 4096
        and first["state"] == last["state"] == "streaming"
        and 0 <= first["event_count"] <= last["event_count"] < 200
        and last["event_count"] - first["event_count"] <= 1
        and row["producer_after_cancel"]["state"] == "cancelled" and row["cancel_observed_ms"] > 0
    )


def pause_ok(probes):
    for protocol in (2, 3):
        rows = probes[f"pressure-h{protocol}"]
        if len(rows) != 1 or rows[0]["protocol"] != protocol or not paused(rows[0]):
            return False
        if rows[0]["verified_upload_bytes"] != 6 << 20 or rows[0]["producer_check_interval_ms"] < 300:
            return False
    rows = probes["pressure-aggregate"]
    return (Counter(row["protocol"] for row in rows) == {2: 4, 3: 4}
            and len({row["probe"] for row in rows}) == 8
            and all(paused(row) and row["producer_check_interval_ms"] >= 1200 for row in rows))


def producer_ok(p):
    return (
        all(type(v) is int and v >= 0 for v in p.values())
        and p["active"] == p["waiting"] == p["live_bytes"] == 0
        and 0 < p["peak_waiting"] <= p["peak_active"] <= SLOTS
        and p["peak_active"] <= p["opened"] == p["closed"]
        and 0 < p["peak_owner_bytes"] <= WINDOW
        and p["peak_owner_bytes"] <= p["peak_bytes"] <= p["peak_active"] * WINDOW
        and p["sent_bytes"] == p["returned_bytes"] + p["retired_bytes"]
        and p["returned_bytes"] > 0 and p["returned_bytes"] % CHUNK == 0
    )


def saturation_ok(rows, *, edge_refused, producer_refused):
    if len(rows) != 1:
        return False
    s = rows[0]
    return (
        s["outcome"] == "ok" and s["held_h2"] == s["held_h3"] == 32
        and s["refused_status"] == 503 and s["upstream_cancelled"] == SLOTS
        and s["identities_recovered"] == 4 and 0 < s["batch_observed_ms"] <= 10000
        and 0 < s["producer_peak_bytes"] <= WINDOW and s["producer_waits"] >= SLOTS
        and 0 <= s["drain_identity_busy"] and 0 <= s["drain_edge_busy"] == edge_refused - 2
        and 0 <= s["drain_producer_busy"] == producer_refused
    )


def socket_peaks(rows):
    """Observe each endpoint separately, retaining empty pre-option sockets."""
    result = {}
    for side in SIDES:
        samples = in_limits = empty = active_outside = single = total = tx = rx = 0
        for row in rows:
            group = row["socket_memory"].get(side, ())
            total = max(total, sum(v["transmit_unsent_bytes"] for v in group))
            for v in group:
                samples += 1
                single = max(single, v["transmit_unsent_bytes"])
                tx = max(tx, v["transmit_queue_bytes"])
                rx = max(rx, v["receive_queue_bytes"])
                if v["transmit_limit_bytes"] == v["receive_limit_bytes"] == WINDOW:
                    in_limits += 1
                elif v["transmit_queue_bytes"] or v["transmit_unsent_bytes"] or v["receive_queue_bytes"]:
                    active_outside += 1
                else:
                    empty += 1
        result[side] = {
            "socket_observations": samples, "limits_32768": in_limits,
            "empty_outside_limits": empty, "nonempty_outside_limits": active_outside,
            "peak_unsent_single": single, "peak_unsent_total": total,
            "peak_transmit_queue": tx, "peak_receive_queue": rx,
        }
    return result


def sockets_ok(sides):
    return set(sides) == set(SIDES) and all(
        v["limits_32768"] > 0 and v["nonempty_outside_limits"] == 0
        and max(v["peak_unsent_single"], v["peak_transmit_queue"], v["peak_receive_queue"])
        <= buffers.STREAM_LIMIT and v["peak_unsent_total"] <= buffers.ADAPTER_LIMIT
        for v in sides.values()
    )


def full_duration_ok(work, resources, lanes):
    if (work["warmup_s"], work["measure_s"], work["sample_s"]) != (300, 1800, 5):
        return False
    return (
        set(lanes) == set(LANES) and set(resources.get("roles", {})) == ROLES
        and all(resources[period] > 0 for period in ("first_samples", "last_samples", "measure_samples"))
        and all(r["rss_gate_pass"] for r in resources["roles"].values())
        and all(r["short"]["offered"] == 18000 and r["upload"]["offered"] == 360
                and r["sse"]["offered"] > 0 and r["observed_sse"]["peak"] == 8 for r in lanes.values())
    )


def negotiated(row):
    lane = row["lane"]
    return (lane in LANES and row["protocol"] == int(lane[-1]) and row["alpn"] == lane
            and row["group"] == "X25519MLKEM768" and row["status"] == 200)


def outcomes(rows, start, duration):
    errors = [r for r in rows if r["outcome"] != "ok"]
    bad_gateway = [r for r in rows if r.get("status") == 502]
    measured = [r for r in rows if start <= r["start_s"] < start + duration]
    return {
        "measured_offered": len(measured),
        "measured_ok": sum(r["outcome"] == "ok" for r in measured),
        "measured_502": sum(r.get("status") == 502 for r in measured),
        "all_offered": len(rows),
        "all_unexpected": len(errors),
        "all_502": len(bad_gateway),
        "all_502_within_10ms_of_boundary": sum(
            abs(r["start_s"] - round(r["start_s"] / 5) * 5) <= 0.010 for r in bad_gateway
        ),
        "invalid_successes": sum(r["outcome"] == "ok" and not negotiated(r) for r in rows),
        "all_failures": dict(Counter(
            f'{r["lane"]}/{r["op"]}/{r["outcome"]}/{r.get("status", 0)}' for r in errors
        )),
    }


def loss_ok(values, *, sustained):
    return set(values) == DIRECTIONS and all(
        row["datagrams"] > 0 and row["injected_drops"] == row["datagrams"] // 200
        and (not sustained or row["injected_drops"] > 0)
        and 0 <= row["injected_loss_percent"] < 1
        for row in values.values()
    )


def all_drained(last, providers):
    return set(last) == providers and all(v == 0 for fields in last.values() for v in fields.values())


def authorization_ok(run):
    mcp = run["mcp_gateway_preflight"]
    return (
        run["authentication"] == {
            "approval": {"approved_status": 204, "unapproved_status": 409},
            "authorized_leases": 2, "player_using_owner_lease_status": 404, "shared_execution": True,
        }
        and mcp["expected_role_and_bearer"] and set(mcp["protocol_versions"]) ==
        {"2025-03-26", "2025-06-18", "2025-11-25"}
        and run["capacity_verdicts"] == dict.fromkeys(policy.CAPACITY_MODES, "PASS")
        and {key: row["verdict"] for key, row in run["capacity"].items()} == run["capacity_verdicts"]
    )


def cleanup_ok(run):
    release, edge = run["release"], run["edge_resources"]
    return (
        run["alternate_lease_release_status"] == [[204, 404], [204, 404]]
        and release["release_status"] == [204, 204] and release["lease_after_release_status"] == [404, 404]
        and release["active_launches"] == 0 and release["child_exited"] and release["elapsed_ms"] <= 10000
        and run["processes_remaining_after_stop"] == 0 and run["service_exit_codes"] == {"engine": 0, "nginx": 0}
        and edge["connections"]["active"] == edge["exchanges"]["active"] == 0
        and 0 < edge["response_buffers_idle"] == edge["response_buffers_allocated"] <= SLOTS
    )


def credits_ok(run):
    edge = run["edge_resources"]
    c = edge["credits"]
    return (
        0 < c["peak"] <= edge["exchanges"]["peak"] <= SLOTS
        and edge["upload_chunk_bytes"] == edge["response_copy_chunk_bytes"] == c["quantum_bytes"] == CHUNK
        and c["private_window_bytes"] == WINDOW and c["provider_headroom_bytes"] == 96 << 10
        and edge["receive_window_per_connection_bytes"] == 128 << 10
        and edge["receive_window_per_stream_bytes"] == 64 << 10
        and 0 < c["peak_upload_outstanding_bytes"] <= WINDOW and c["upload_waits"] > 0
        and min(c["upload_acknowledgements"], c["download_acknowledgements"]) > 0
        and c["peak"] <= c["opened"] == c["closed"]
        and c["active"] == c["invalid"] == run["remaining_credit_sockets"] == 0
    )


def admission_ok(edge):
    return (
        0 < edge["connections"]["peak"] <= edge["connections"]["limit"] == 32
        and edge["connections"]["refused"] == 0 and edge["max_request_streams_per_connection"] == 16
        and 0 < edge["exchanges"]["peak"] <= edge["exchanges"]["limit"] == SLOTS
    )


def fixed_workload(work):
    return (
        work["injected_packet_loss"] == 0.5 and work["lanes"] == LANES
        and work["shorts_per_lane_per_second"] == 10 and work["sse_per_lane"] == 8
        and work["sse_events"] == 24 and work["sse_event_bytes"] == 8192 and work["sse_interval_ms"] == 40
        and work["upload_bytes"] == 1048576 and work["upload_interval_s"] == 5
    )


def provider_peaks(path):
    """Include phase edges, shutdown and incomplete export intervals."""
    result = {}
    for row in buffers.load_prefixed(path, "engine-provider"):
        buffers.add_gauges(result.setdefault(row["provider"], {}), row["gauges"])
    return {key: {field: [v["peak_single_owner_bytes"], v["peak_all_owners_bytes"]]
                  for field, v in gauges.items()} for key, gauges in result.items()}


def provider_ok(peaks):
    required = {
        "asyncio_ssl": ("browser_tls_total", "browser_selector_write_buffer", "browser_bio_output"),
        "tls": ("client_input_total", "client_record_write", "server_input_total", "server_record_write"),
        "quic": ("stream_sent_awaiting_ack_or_loss", "stream_retransmit"),
    }
    return (
        all(set(names) <= peaks.get(key, {}).keys() for key, names in required.items())
        and peaks["asyncio_ssl"]["browser_tls_total"][0] > 0
        and peaks["quic"]["stream_sent_awaiting_ack_or_loss"][0] > 0
        and all(one <= buffers.STREAM_LIMIT and total <= buffers.ADAPTER_LIMIT
                for fields in peaks.values() for one, total in fields.values())
    )


def client_drained(path, phase):
    client = buffers.load_prefixed(path, f"{phase}-provider")
    last = buffers.last_live_bytes(row for row in client if row["kind"] == "buffer")
    return all_drained(last, {"tls", "quic"})


def provider_coverage(path, run):
    # Check each producer's range independently. Engine and Go records
    # have their own writers and need not be interleaved on disk.
    t0 = run["provider_phase_windows"]["sustained"]["start_ns"]
    stamps = {}
    for row in buffers.load_prefixed(path, "engine-provider"):
        elapsed = (row["time_ns"] - t0) / 1e9
        if elapsed >= 0:
            stamps.setdefault(row["provider"], []).append(elapsed)
    return {
        provider: {"rows": len(times), "first_s": times[0], "last_s": times[-1],
                   "max_gap_s": max((b - a for a, b in itertools.pairwise(times)), default=None)}
        for provider, times in stamps.items()
    }


def coverage_ok(values, duration):
    # Do not accept a missing interior longer than a full five-second
    # resource sampling interval, even if the endpoints survived.
    return set(values) == {"tls", "quic", "asyncio_ssl"} and all(
        0 <= item["first_s"] <= 1 and item["last_s"] >= duration - 1 and item["rows"] > 1
        and 0 < item["max_gap_s"] <= 5
        for item in values.values()
    )


def private_hop_ok(credits):
    return (
        credits.get("backhaul_cancelled_uploads") == 2
        and 0 <= credits["backhaul_cancelled_uploads_wrapped"] <= 2
        and not any(credits[name] for name in (
            "engine_502", "backhaul_eof", "backhaul_other", "backhaul_cancel",
            "backhaul_reset", "backhaul_timeout", "backhaul_no_address",
        ))
    )


def interrupted(path, run):
    """Retain an incomplete observer attempt as evidence without inferring missing peaks."""
    if run["status"] != "incomplete":
        raise ValueError("expected an interrupted observation")
    workload = run["workload"]
    return {
        "checks": {"collected": False, "provider_coverage": False},
        "status": run["status"],
        "environment": run["environment"],
        "raw_file_sha256": buffers.trace_hashes(path, run["provider_phase_windows"]),
        "server_coverage": provider_coverage(path, run),
        "outcomes": outcomes(buffers.load_prefixed(path, "sustained"), workload["warmup_s"], workload["measure_s"]),
        "edge_resources": run["edge_resources"], "managed_transport_errors": run["managed_transport_errors"],
        "release": run["release"], "processes_remaining_after_stop": run["processes_remaining_after_stop"],
    }


def diagnostics(path):
    samples = buffers.load_prefixed(path, "observer-heartbeat")
    first, last = samples[0], samples[-1]
    if "vm_total_ticks" not in first:
        return {}
    engine = [row for row in samples if "engine_run_ns" in row]
    total = last["vm_total_ticks"] - first["vm_total_ticks"]
    output = {
        "vm_idle_percent": round((last["vm_idle_ticks"] - first["vm_idle_ticks"]) * 100 / total, 3),
        "vm_iowait_percent": round((last["vm_iowait_ticks"] - first["vm_iowait_ticks"]) * 100 / total, 3),
        "vm_min_available_bytes": min(row["vm_available_bytes"] for row in samples),
        "peak_cgroup_memory_bytes": max(row["memory_bytes"] for row in samples),
        "oom_kills": last["oom_kills"] - first["oom_kills"],
        "disk_read_bytes": last["read_bytes"] - first["read_bytes"],
        "disk_written_bytes": last["written_bytes"] - first["written_bytes"],
        "engine_samples": len(engine),
    }
    if len(engine) >= 2:
        output["engine_run_s"] = (engine[-1]["engine_run_ns"] - engine[0]["engine_run_ns"]) / 1e9
        output["engine_runnable_wait_s"] = (
            engine[-1]["engine_runnable_wait_ns"] - engine[0]["engine_runnable_wait_ns"]
        ) / 1e9
    return output


def observed(path):
    provider = buffers.summarize(path)
    run = policy.summarize(path)
    phases = provider["phases"]
    probes = {name: row["probe_outcomes"] for name, row in phases.items() if name != "sustained"}
    loss = {name: row.get("quic_impairment", {}) for name, row in phases.items() if name != "pressure-h2"}
    work = run["workload"]
    rows = buffers.load_prefixed(path, "sustained")
    stats = outcomes(rows, work["warmup_s"], work["measure_s"])
    peaks = provider_peaks(path)
    coverage = provider_coverage(path, run)
    sockets = {
        phase: socket_peaks(buffers.load_prefixed(path, phase + "-resources"))
        # Capacity preflights acquire identity evidence only. The socket
        # sampler is enabled for each pressure and workload phase.
        for phase in phases
    }
    edge = run["edge_resources"]
    checks = {
        "authenticated_capacity": authorization_ok(run),
        "fixed_workload": fixed_workload(work),
        "completed_with_verified_tls": stats["all_unexpected"] == stats["invalid_successes"] == 0
        and all(lane[op]["completed_ok"] > 0 for lane in run["sustained"].values()
                for op in ("short", "sse", "upload")),
        "admission_limits": admission_ok(edge),
        "edge_reservation": provider["edge_reservation"]["configured_reservation_within_limits"],
        "loss_both_directions": PRESSURE <= phases.keys()
        and all(loss_ok(counts, sustained=name == "sustained") for name, counts in loss.items()),
        "ten_slow_readers": pause_ok(probes),
        "observed_server_provider_peaks": provider_ok(peaks),
        "provider_coverage": coverage_ok(coverage, work["warmup_s"] + work["measure_s"]),
        "private_socket_samples": run["socket_memory_tcp_unsent"] and all(sockets_ok(v) for v in sockets.values()),
        "service_and_lease_cleanup": cleanup_ok(run),
        "provider_drain": all_drained(provider["last_server_live_bytes"], {"tls", "quic", "asyncio_ssl"})
        and all(client_drained(path, name) for name in run["provider_phase_windows"]),
    }
    if "credits" in edge:
        checks["edge_credits"] = credits_ok(run)
    if "producer_credits" in run:
        checks.update(candidate_checks(run, probes))
    if work["warmup_s"] == 300 or work["measure_s"] == 1800:
        checks["sustained_rss_and_offered_work"] = full_duration_ok(work, run["resources"], run["sustained"])
    return {
        "checks": checks, "outcomes": stats, "raw_file_sha256": provider["raw_file_sha256"],
        "reservation": provider["edge_reservation"], "original_witness": provider["end_to_end_witness"],
        "observed_server_peaks_single_total_bytes": peaks, "loss": loss, "private_sockets": sockets,
        "probes": probes, "server_coverage": coverage,
        "pressure_context": diagnostics(path) if "observer_heartbeat" in run else {},
        "sustained_post_warmup": phases["sustained"]["post_warmup_provider"],
        **{key: run[key] for key in (
            "edge_resources", "producer_credits", "managed_transport_policy", "managed_transport_errors",
            "observer_heartbeat", "resources", "sustained", "environment", "release", "workload",
            "edge_sha256", "client_sha256", "fixture_sha256", "credit_fixture_sha256",
        ) if key in run},
    }


def candidate_checks(run, probes):
    edge = run["edge_resources"]
    c, producer = edge["credits"], run["producer_credits"]
    errors = run["managed_transport_errors"]
    refusals = edge["exchanges"]["refused"]
    saturated = "pressure-saturation" in probes
    checks = {
        "managed_duplex": duplex_ok(probes["pressure-duplex"]),
        "producer_bytes": producer_ok(producer) and producer["opened"] <= c["opened"],
        "early_expiry": run["managed_transport_policy"] == {"idle_expiry_s": 4.0, "connect_retries": 0},
        "no_private_failures": {"ReadError", "WriteError", "RemoteProtocolError", "other", "returned_502"}
        <= errors.keys() and not any(errors.values()) and private_hop_ok(c),
    }
    if saturated:
        checks["all_64"] = (
            c["peak"] == edge["exchanges"]["peak"] == producer["peak_active"] == SLOTS
            and run["credit_lease_release"] == [[204, 404], [204, 404]]
            and saturation_ok(probes["pressure-saturation"], edge_refused=refusals,
                              producer_refused=producer["refused"])
        )
    else:
        checks["no_refusals"] = refusals == producer["refused"] == 0
    return checks


BASE_CHECKS = {
    "authenticated_capacity", "fixed_workload", "completed_with_verified_tls", "admission_limits",
    "edge_reservation", "loss_both_directions", "ten_slow_readers", "observed_server_provider_peaks",
    "private_socket_samples", "service_and_lease_cleanup", "provider_drain", "provider_coverage",
}


def selected_trial_ok(run, *, full):
    required = BASE_CHECKS | {"edge_credits", "producer_bytes", "managed_duplex", "no_private_failures", "early_expiry"}
    required |= {"sustained_rss_and_offered_work", "no_refusals"} if full else {"all_64"}
    return required <= run["checks"].keys() and all(run["checks"].values())


def same_code(runs, *, rollback=None):
    if not runs:
        return False
    helpers = runs[0].get("credit_fixture_sha256") or {}
    if set(helpers) != {"credited_app.py", "http3_backpressure.py"} or not all(helpers.values()):
        return False
    if any(r.get("credit_fixture_sha256") != helpers for r in runs):
        return False
    if rollback is not None:
        if "credit_fixture_sha256" in rollback:
            return False
        runs = [*runs, rollback]
    builds = {
        (r["edge_sha256"], r["client_sha256"], r["fixture_sha256"], r["environment"]["declared_vm"]["LAB_REVISION"])
        for r in runs
    }
    return len(builds) == 1 and all(next(iter(builds)))


def control_witness(run):
    gate = run["original_witness"]
    return (
        gate["observed_tls_per_stream_limit_exceeded"]
        and gate["observed_one_hop_unsent_limit_exceeded"]
        and "credits" not in run["edge_resources"] and "producer_credits" not in run
        and run["reservation"]["per_stream_bytes"] == 192 << 10
        and run["reservation"]["aggregate_bytes"] == buffers.ADAPTER_LIMIT
    )


def trial(path):
    """Independently replay the deliberately crossed request boundaries."""
    raw = path.read_bytes()
    run = json.loads(raw)
    counts = Counter()
    cases = set()
    for r in run["cases"]:
        key = r["policy"], r["case"], r["repeat"]
        cases.add(key)
        counts["/".join((r["policy"], r["case"], r["outcome"]))] += 1
    expected = {(p, c, i) for p in ("early", "equal") for c in ("short", "control", "cross") for i in range(8)}
    verified = (
        cases == expected and len(run["cases"]) == len(cases) and run["server_idle_s"] == 5
        and run["server_completions"] == {"GET": 48, "POST": 40}
        and all(trial_case_ok(row) for row in run["cases"])
    )
    return {
        "verified": verified, "versions": run["versions"], "outcomes": dict(counts),
        "server_completions": run["server_completions"], "sha256": hashlib.sha256(raw).hexdigest(),
    }


def trial_case_ok(row):
    equal = row["policy"] == "equal"
    crossed = row["case"] == "cross"
    if row["attempts"] != 1 or row["expiry_s"] != (5 if equal else 4):
        return False
    if row["fresh"] != (not equal and row["case"] != "short"):
        return False
    if row["idle_s"] != (0.05 if row["case"] == "short" else 4.8):
        return False
    if row["injected_prewrite_stall_s"] != (0.4 if crossed else 0):
        return False
    if crossed and not row["selected_at_s"] < 5 <= row["writing_at_s"]:
        return False
    if equal and crossed:
        return row["outcome"] in {"ReadError", "RemoteProtocolError", "WriteError"}
    return row["outcome"] == "ok"


def compare(root):
    directories = sorted(path.parent for path in root.glob("*/run.json"))
    names = {path.name for path in directories}
    if not {"control", "rollback", "equal-expiry", "candidate", "saturation"} <= names:
        raise ValueError("missing pressure control, full profile, saturation, or rollback")
    runs = {path.name: observed(path) for path in directories if path.name != "interrupted-observer"}
    if "interrupted-observer" in names:
        damaged = root / "interrupted-observer"
        runs[damaged.name] = interrupted(damaged, json.loads((damaged / "run.json").read_text()))
    trials = {file.name: trial(file) for file in sorted(root.glob("pool-*.json"))}
    chosen = runs["candidate"]
    pressure = [r for n, r in runs.items() if n == "saturation" or n.startswith("saturation-")]
    rollback = runs["rollback"]
    baseline = runs["equal-expiry"]
    mandatory = BASE_CHECKS - {"observed_server_provider_peaks", "private_socket_samples"}
    checks = {
        "reproduced_original_witnesses": control_witness(runs["control"]),
        "matched_long_workload": chosen["workload"] == baseline["workload"]
        and chosen["environment"] == baseline["environment"] | {"declared_vm": chosen["environment"]["declared_vm"]}
        and all(chosen["environment"]["declared_vm"][key] == baseline["environment"]["declared_vm"][key]
                for key in ("LAB_IMAGE", "LAB_GO_VERSION", "LAB_HOST_HARDWARE")),
        "fixed_build": same_code([chosen, baseline, *pressure], rollback=rollback),
        "equal_expiry_observed": baseline["managed_transport_policy"] ==
        {"idle_expiry_s": 5.0, "connect_retries": 0} and all(
            baseline["checks"][key] for key in (
                "provider_coverage", "provider_drain", "authenticated_capacity",
                "fixed_workload", "loss_both_directions", "managed_duplex", "producer_bytes",
                "edge_credits", "service_and_lease_cleanup",
            )
        ),
        "pool_crossing": "pool-linux.json" in trials and all(t["verified"] for t in trials.values()),
        "candidate": selected_trial_ok(chosen, full=True),
        "saturation": all(selected_trial_ok(run, full=False) for run in pressure),
        "rollback": control_witness(rollback) and all(rollback["checks"][key] for key in mandatory),
    }
    return {
        "scope": "Joint observations for the cooperative managed fixture in an isolated Linux lab",
        "full_P04": "BLOCKED", "go_default": "off", "checks": checks,
        "lab_comparison": "PASS" if all(checks.values()) else "INCOMPLETE_OR_FAILED",
        "keepalive": trials, "runs": runs,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--single", action="store_true", help="inspect one raw run without awarding a profile verdict")
    args = parser.parse_args()
    result = observed(args.directory) if args.single else compare(args.directory)
    print(json.dumps(result, sort_keys=True, indent=2))
