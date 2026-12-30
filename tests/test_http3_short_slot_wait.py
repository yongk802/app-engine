"""The private slot wait client is a separate build and evidence type."""
import importlib
import json
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1] / "scripts" / "http3-buffer-lab"


@pytest.fixture
def builder(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    return importlib.import_module("build_short_slot_wait")


def test_wait_diagnostic_cannot_enter_a_standard_result(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB.parent))
    import summarize_http3_resource_policy as report

    row = {"op": "short", "lane": "h3", "start_s": 310.0, "end_s": 310.003, "outcome": "ok",
           "status": 200, "protocol": "HTTP/3", "alpn": "h3", "group": "X25519MLKEM768"}
    assert report.workload([row], 300, 1500)["completed_ok"] == 1
    row["short_slot_wait_v1_ns"] = {"wait": 310000000000}
    with pytest.raises(ValueError, match="short slot wait"):
        report.workload([row], 300, 1500)


def test_never_reuse_a_build_directory(builder, tmp_path):
    with pytest.raises(FileExistsError):
        builder.build(tmp_path)
    assert not list(tmp_path.iterdir())


def test_extend_only_pinned_client_and_keep_its_control(builder, tmp_path, monkeypatch):
    client = LAB.parent / "http3-edge/cmd/resource-client"
    source = (client / "main.go").read_text()
    dispatch = importlib.import_module("dispatch_overlay")
    before = dispatch.client(source)
    clock = (LAB / "dispatch_client.go.in").read_text()
    root = tmp_path / "lab"
    base = {
        str(client / "main.go"): str(root / "client_main.go"),
        str(client / "lab_dispatch.go"): str(root / "dispatch_client.go"),
        str(client.parent.parent / "main.go"): str(root / "edge_main.go"),
    }

    def pinned(path, **flags):
        assert path == root and flags == dict(queues=True, joint=True, dispatch=True, changes=True)
        (root / "client_main.go").write_text(before)
        (root / "dispatch_client.go").write_text(clock)
        (root / "overlay.json").write_text(json.dumps({"Replace": base}))

    monkeypatch.setattr(builder, "create_overlay", pinned)
    variant = builder.build(root)
    assert variant == root / "short-slot-wait-v1.json"
    assert json.loads((root / "overlay.json").read_text()) == {"Replace": base}
    assert (root / "client_main.go").read_text() == before
    assert (root / "dispatch_client.go").read_text() == clock
    after = json.loads(variant.read_text())["Replace"]
    modified = {Path(p) for p in after if after[p] != base.get(p)}
    assert modified == {client / n for n in ("main.go", "lab_dispatch.go", "short_slot_wait.go",
                                             "short_slot_wait_test.go")}
    patched = Path(after[str(client / "main.go")]).read_text()
    assert 'json:"short_slot_wait_v1_ns,omitempty"' in patched
    assert "r.epoch == 0" in patched and "r.scheduleShorts(l, duration)" in patched
    assert 'r.schedule(l, duration, 5*time.Second, "upload", 1)' in patched
    assert patched[patched.index("func (r *run) schedule("):patched.index("// Keep the signed")] == (
        before[before.index("func (r *run) schedule("):before.index("// Keep the signed")]
    )
    for bad in (before.replace('"short", 6', '"short", 7'), before.replace("100*time.Millisecond", "50*time.Millisecond"),
                before.replace("result.Dispatch.Send = stampNS()", "changed")):
        with pytest.raises(ValueError):
            builder.client(bad)
