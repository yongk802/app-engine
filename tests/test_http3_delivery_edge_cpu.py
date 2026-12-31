"""Offline checks on the deployment-independent CPU investigation."""
from collections import Counter
from pathlib import Path

import pytest


@pytest.fixture
def proof(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_delivery_edge_cpu
    return http3_delivery_edge_cpu


def test_preserve_profile_controls_and_no_reuse_of_training(proof):
    rows = proof.schedule()
    assert [r["order"] for r in rows[:4]] == [["socket"], ["socket"], ["cpu"], ["cpu"]]
    assert all(r["phase"] == "preflight" for r in rows[4:6])
    timing = rows[6:]
    assert len(timing) == 12 and all(r["phase"] == "timing" for r in timing)
    assert Counter(n for r in timing for n in r["order"]) == {"one": 12, "pgo": 12, "caddy": 8, "nginx": 8}
    assert not any({"cpu", "socket"} & set(r["order"]) for r in rows[4:])
    assert len({(r["spec"]["seed"], r["spec"]["workloads"][0]) for r in timing}) == 4
    assert all(r["spec"]["n"] == 200 for r in timing)
    for side in ("pgo", "one"):
        assert sum(r["order"].index(side) < r["order"].index("one" if side == "pgo" else "pgo")
                   for r in timing) == 6
    for seed in proof.path.SEEDS:
        assert sum(r["spec"]["seed"] == seed for r in timing) == 6
    assert [r["spec"]["n"] for r in rows[:6]] == [32, 32, 200, 200, 32, 32]


def test_socket_meter_cannot_overstate_batching(proof):
    row = {"calls": 1000, "bytes": 1600000, "gso": 600, "batched": 200, "datagrams": 1300, "errors": 0}
    assert proof.socket_counts(row, 1000000) == row
    for patch in ({"errors": 1}, {"bytes": 8}, {"gso": 199}, {"batched": 400}, {"datagrams": True},
                  {"calls": 0}, {"datagrams": 120000}, {"sensitive": 0}):
        with pytest.raises(ValueError):
            proof.socket_counts(row | patch, 1000000)


def test_histogram_rejects_unknown_fields_and_missed_samples(proof):
    stack = ["runtime.schedule", "internal/poll.(*FD).WriteMsgInet4", "crypto/tls.(*Conn).Read"]
    mask = proof.mask(stack)
    values = proof.counts([[mask, 221]])
    assert values["samples"] == values["schedule"] == values["tls"] == 221
    assert values["quic"] == 0
    for rows in ([], [[mask, 0]], [[mask, 1], [mask, 1]], [[1 << len(proof.RULES), 1]], [[True, 2]]):
        with pytest.raises(ValueError):
            proof.counts(rows)


def test_gain_requires_lower_cpu_and_preserved_latency_and_rate(proof):
    data = {k: {"lower": .99, "upper": 1.01} for k in proof.screen.METRICS}
    data["cpu"] = {"lower": .91, "upper": .98}
    assert proof.preserved(data)
    for key, limit in (("cpu", 1), ("p50", 1.101), ("first_p95", 1.101), ("p95", 1.101)):
        assert not proof.preserved(data | {key: {"lower": .9, "upper": limit}})
    assert not proof.preserved(data | {"throughput": {"lower": .949, "upper": 1.01}})


def test_linker_must_resolve_the_real_test_package(proof):
    import run_http3_delivery_edge_cpu as study
    for kind in ("socket", "cpu"):
        options = study.ldflags(kind)
        assert options == ("-ldflags=-X=app-engine-http3-edge.studyProcs=1 "
                           "-X=app-engine-http3-edge.linkMeasure=" + kind)
        with pytest.raises(ValueError):
            study.check_symbols(kind, {"app-engine-http3-edge.studyProcs", "app-engine-http3-edge.linkMeasure"})
    assert study.ldflags("pgo") == "-ldflags=-X=main.studyProcs=1"
    study.check_symbols("pgo", {"main.studyProcs.str"})
    with pytest.raises(ValueError):
        study.check_symbols("pgo", {"main.studyProcs.str", "main.linkMeasure.str"})


def test_invalid_linker_target_stopped_before_traffic(proof):
    from hashlib import sha256

    directory = Path(__file__).resolve().parents[1] / "benchmarks/results/http3-static-delivery/linux-edge-cpu-stopped-1"
    for filename, expected in (
        ("plan.json.gz", "9e322bcb9eac18c7b6631cea8235ae87f9ed2692f7dcde237369df20a898c264"),
        ("block-01.json.gz", "f207168e6804ca8e4986d6b11d521097380f67b12c85364f1741a5a9562098b8"),
    ):
        assert sha256((directory / filename).read_bytes()).hexdigest() == expected
    plan = proof.ref.load(directory / "plan.json.gz")
    assert plan["base"]["inputs"]["source"] == "363a6bcf4cd7506dcf6f3121574bcbf25af437a2"
    block = proof.ref.load(directory / "block-01.json.gz")
    assert block["status"] == "stopped" and block["phase"] == "socket"
    arm, = block["arms"]
    assert arm["status"] == "FAIL" and arm["stage"] == "listen"
    assert arm["result"]["cells"] == [] and arm["cleanup"] == {"app": "absent"}
    assert "before" not in arm and "after" not in arm


def test_native_only_separate_from_incomplete_proxy_study(proof):
    original = proof.schedule()
    rows = proof.schedule(native=True)
    assert len(rows) == len(original) == 18 and proof.NATIVE != proof.SCHEMA
    assert rows[:4] == original[:4]
    for old, new in zip(original[4:], rows[4:], strict=True):
        assert new == old | {"order": [n for n in old["order"] if n in ("one", "pgo")]}
        assert sorted(new["order"]) == ["one", "pgo"]
    assert sum(r["order"][0] == "pgo" for r in rows[6:]) == 6
    assert proof.CONTROLS == ("one", "nginx", "caddy")
    import run_http3_delivery_edge_cpu as study
    assert study.run.__kwdefaults__ == {"native": False}


def test_fill_receipt_requires_exact_bins_and_capacity(proof):
    older = {"calls": 1000, "bytes": 1600000, "gso": 600, "batched": 200, "datagrams": 1300, "errors": 0}
    data = older | {"interrupted": 1, "receives": 10, "messages": 19, "overlap": 3, "gso_20k": 600, "short_tail": 9, "no_room": 2,
                    "rx_1": 7, "rx_2": 2, "rx_3": 0, "rx_4": 0, "rx_5": 0, "rx_6": 0, "rx_7": 0, "rx_8": 1}
    assert proof.socket_counts(data, 1000000, fill=True) == data
    with pytest.raises(ValueError):
        proof.socket_counts(older, 1000000, fill=True)
    for bad in ({"interrupted": 2}, {"messages": 18}, {"rx_1": 8}, {"receives": 9}, {"rx_8": True}, {"rx_9": 0}, {"rx_7": -1},
                {"overlap": 1000}, {"no_room": 201}, {"short_tail": 599}, {"gso_20k": 599}, {"errors": 1}):
        with pytest.raises(ValueError):
            proof.socket_counts(data | bad, 1000000, fill=True)
