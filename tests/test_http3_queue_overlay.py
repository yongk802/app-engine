"""Guard the lab-only observer against missing or ambiguous source hooks."""
import importlib
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1] / "scripts" / "http3-buffer-lab"


@pytest.fixture
def overlay(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    return importlib.import_module("queue_overlay")


def test_h2_counts_queued_bytes_and_drops_cancelled_frames(overlay):
    source = """type stream struct {
}
func (sc *serverConn) writeDataFromHandler(stream *stream, data []byte, endStream bool) error {
  sc.writeSched.Push(wr)
  if wr, ok := sc.writeSched.Pop(); ok {
  }
  sc.writeSched.CloseStream(st.id)
}"""
    text = overlay.http2(source)
    assert text.index("AppEngineLabHandler(stream, len(data))") < text.index("sc.writeSched.Push")
    assert "defer tls.AppEngineLabHandler(stream, 0)" in text
    assert text.index("labScheduled += n") < text.index("sc.writeSched.Push")
    assert text.index("labScheduled -= n") > text.index("sc.writeSched.Pop")
    assert text.index("tls.AppEngineLabScheduled(st, 0)") > text.index("sc.writeSched.CloseStream")
    for broken in (source.replace("sc.writeSched.Pop", "unexpected"), source + "\nsc.writeSched.Push(wr)"):
        with pytest.raises(ValueError):
            overlay.http2(broken)


def test_udp_takes_ownership_before_enqueue_and_releases_after_write(overlay):
    source = """type sendQueue struct {
}
func (h *sendQueue) Send(p *udp.PacketBuffer, gsoSize uint16, ecn protocol.ECN) {
    select {
    case <-h.runStopped:
    default:
    }
}
func (h *sendQueue) Run() error {
    if err := h.conn.Write(e.buf.Data, e.gsoSize, e.ecn); err != nil {
    }
}"""
    data = overlay.datagrams(source)
    assert data.index("h.labWire.add(size)") < data.index("select {")
    assert "h.labWire.add(-size)" in data
    assert data.index("h.labWire.add(-len(e.buf.Data))") > data.index("h.conn.Write")
    with pytest.raises(ValueError):
        overlay.datagrams(source.replace("h.conn.Write", "h.other"))


@pytest.mark.parametrize("key", ["vcs.revision", "vcs.modified", "GOARCH", "GOOS", "CGO_ENABLED"])
def test_preflight_rejects_dirty_mismatched_or_unstamped_binaries(monkeypatch, key):
    monkeypatch.syspath_prepend(str(LAB))
    provenance = importlib.import_module("queue_build")
    revision = "a" * 40
    fields = {"vcs.revision": revision, "vcs.modified": "false", "vcs": "git", "GOARCH": "arm64",
              "GOOS": "linux", "CGO_ENABLED": "0"}

    def render():
        return "bin: go1.27.5\n" + "\n".join(f"\tbuild\t{k}={v}" for k, v in fields.items())

    assert provenance.checked(render(), revision)["vcs.revision"] == revision
    with pytest.raises(ValueError):
        provenance.checked(render().replace("go1.27.5", "go1.27.2"), revision)
    fields[key] = "true" if key == "vcs.modified" else "wrong"
    with pytest.raises(ValueError):
        provenance.checked(render(), revision)
    del fields[key]
    with pytest.raises(ValueError):
        provenance.checked(render(), revision)
