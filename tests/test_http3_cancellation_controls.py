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
