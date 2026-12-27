"""Only the fault-control guest may pause its own disposable fixture."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"


@pytest.mark.parametrize("which", ["before", "after"])
def test_only_the_target_probe_pauses_and_order_is_real(monkeypatch, tmp_path, which):
    monkeypatch.syspath_prepend(str(SCRIPTS / "http3-buffer-lab/isolated"))
    import pause_fixture as control

    source = (SCRIPTS / "transport_benchmark_app.py").read_bytes()
    path = tmp_path / "held.py"
    path.write_bytes(control.variant(source, which))
    spec = importlib.util.spec_from_file_location("held_test", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "held_test", module)
    spec.loader.exec_module(module)
    seen = []
    target = module.open_probe("resource-pressure-h2")
    clock = SimpleNamespace(monotonic_ns=lambda: 11, sleep=lambda seconds: seen.append((seconds, target.state)))
    monkeypatch.setattr(module, "time", clock)
    module.open_probe("resource-pressure-h3").finish("cancelled")
    assert not seen
    target.finish("cancelled")
    assert seen == [(2.35, "streaming" if which == "before" else "cancelled")]
    assert target.observed_ns == 11 and target.state == "cancelled"
    with pytest.raises(ValueError):
        control.variant(source, "other")
    with pytest.raises(ValueError):
        control.variant(b"", which)


@pytest.mark.parametrize("which", ["before", "after"])
def test_incomplete_timeouts_cannot_certify_terminal_state_by_themselves(monkeypatch, which):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import summarize_http3_private_diagnostics as evidence

    root = SCRIPTS.parent / "benchmarks/results/2026-12-27-http3-private-tcp-diagnostics"
    row = evidence.failure(root/("timeout-" + which))
    assert row["same_single_pending_poll"] and row["terminal_before_deadline"] == (which == "after")
    assert 0 <= row["edge_ms"] < 2000
    assert row["client_failure"] == "poll_deadline"
    assert row["observer_missing"] == ["app"]
    assert row["unread_bytes"] == 286 and row["app_cpu_delta_ticks"] == 0
