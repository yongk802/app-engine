from pathlib import Path

import pytest


@pytest.fixture
def safety(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_scheduling_safety
    return run_http3_scheduling_safety


def test_all_active_profiles_explicit_and_unadvertised(safety):
    schedule = safety.design()
    assert [s["operation"] for s in schedule] == ["cancel"] * 5 + ["drain"]
    assert all(sorted(s["profiles"]) == ["edge-h1", "edge-h2", "edge-h3"] for s in schedule)
    assert all(sorted(s["order"]) == ["auto", "four", "one", "two"] for s in schedule)
    d = safety.Delivery("two")
    env = dict(APP_ENGINE_TRANSPORT_PROFILE="go-lab", APP_ENGINE_NATIVE_HTTP3="1",
               APP_ENGINE_TRANSPORT_DIAGNOSTICS="1", APP_ENGINE_HTTP3_TLS_PROFILE="hybrid-required")
    d.configure("edge-h2", env)
    assert env["APP_ENGINE_HTTP3_STATIC_LAB"] == env["APP_ENGINE_HTTP3_STATIC_WORKER"] == "1"
    assert env["APP_ENGINE_HTTP3_ADVERTISE"] == "0"
    with pytest.raises(ValueError):
        d.configure("direct", env)
    for flag in ("APP_ENGINE_HTTP3_TLS_PROFILE", "APP_ENGINE_NATIVE_HTTP3", "APP_ENGINE_TRANSPORT_DIAGNOSTICS"):
        with pytest.raises(ValueError):
            d.configure("edge-h3", env | {flag: "0"})


def test_managed_cannot_consume_static_lease_or_worker(safety, monkeypatch):
    reads = dict.fromkeys(("identity_hits", "identity_dials", "late_identity_fresh", "dials", "hits", "peak_idle"), 0)
    workers = dict.fromkeys(("active", "peak", "admitted", "completed", "failed", "fallback",
                             "failed_before_eof", "failed_at_terminal"), 0) | {"limit": 8, "chunk": 65536}
    row = {"parallelism": {"automatic": 16, "selected": 2, "final": 2},
           "workers": workers, "counters": {"private_reads": reads}}
    monkeypatch.setattr(safety.study, "counters", lambda *_: row["counters"])
    monkeypatch.setattr(safety.lab, "clean", lambda _: True)
    safety.check_delivery(row, "two")
    with pytest.raises(ValueError):
        safety.check_delivery(row, "four")
    for key in reads:
        with pytest.raises(ValueError):
            reads[key] = 1
            safety.check_delivery(row, "two")
        reads[key] = 0
    workers.update(completed=1, admitted=1, peak=1)
    with pytest.raises(ValueError):
        safety.check_delivery(row, "two")
