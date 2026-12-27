"""Extend only the pinned, opt-in Go observer build with live queue snapshots."""
from pathlib import Path

from build_overlay import edit_function, insert_once

HERE = Path(__file__).resolve().parent

LEVELS = """
// This revision is independent of the exporter's resettable counters.
func AppEngineLabLevels() map[string]any {
    labBuffers.Lock()
    defer labBuffers.Unlock()
    levels := make(map[string][2]int, len(labBuffers.gauges))
    for name,gauge := range labBuffers.gauges {
        largest := 0
        for _, live := range gauge.owners {
            largest = max(largest, live)
        }
        levels[name] = [2]int{gauge.Live, largest}
    }
    return map[string]any{"version": labBuffers.version, "bytes": levels}
}
"""

RECEIVE = """
// Count only readable STREAM bytes, including reassembly, under s.mutex.
// After abandonment unread storage is no longer eligible for delivery.
func (s *ReceiveStream) labUnread() {
    n := 0
    if !s.cancelledLocally && !s.isRemoteCancellationEffective() && s.closeForShutdownErr == nil {
        n = max(0, len(s.currentFrame)-s.readPosInFrame)
        for _, entry := range s.frameQueue.queue {
            n += len(entry.Data)
        }
    }
    labBufferSet("stream_receive_unread", s, n)
}
"""


def meter(text):
    text = insert_once(text, "var labBuffers = struct {", "var labBuffers = struct {\n\tversion uint64")
    return insert_once(text, "gauge.Changes++", "gauge.Changes++\n\tlabBuffers.version++") + LEVELS


def receive_h2(text):
    text = insert_once(text, 'import (', 'import (\n\t"crypto/tls"')
    for method in ("Read", "Write", "closeWithError"):
        text = edit_function(text, "func (p *pipe) " + method + "(", [
            ("defer p.mu.Unlock()", "defer p.mu.Unlock()\n\tdefer p.labUnread()"),
        ])
    return text + """
func (p *pipe) labUnread() {
    n := 0
    if p.b != nil {
        n = p.b.Len()
    }
    tls.AppEngineLabH2Unread(p, n)
}
"""


def receive_quic(text):
    for method in ("Read", "CancelRead", "handleStreamFrame", "handleResetStreamFrame", "closeForShutdown"):
        text = edit_function(text, "func (s *ReceiveStream) " + method + "(", [
            ("s.mutex.Unlock()", "s.labUnread()\n\ts.mutex.Unlock()"),
        ])
    for method, tabs in (("readImpl", 3), ("peekImpl", 2)):
        indent = "\n" + "\t" * tabs
        text = edit_function(text, "func (s *ReceiveStream) " + method + "(", [
            (indent + "s.mutex.Unlock()", indent + "s.labUnread()" + indent + "s.mutex.Unlock()"),
        ])
    return text + RECEIVE


def credit(text):
    text = edit_function(text, "func (x *exchangeCredit) close(", [
        ("<-x.ready", "<-x.ready\n\tlabDetach(x)"),
    ])
    text = edit_function(text, "func (r *creditUpload) Read(", [
        ("r.returned = value", "r.returned = value\n\t\tlabCreditSize(x, 1, int(r.sent-r.returned))"),
        ("r.sent += uint64(n)", "r.sent += uint64(n)\n\tlabCreditSize(x, 1, int(r.sent-r.returned))"),
    ])
    return edit_function(text, "func (r *creditDownload) Read(", [
        ("n, err := r.ReadCloser.Read", "labCreditSize(r.exchange, 2, 0)\n\tn, err := r.ReadCloser.Read"),
        ("previous := r.received", "labCreditSize(r.exchange, 2, n)\n\tprevious := r.received"),
    ])


def extend(edge, tls, quic, replacements, dest, add):
    def revise(path, edit):
        copy = Path(replacements[str(path)])
        if copy.parent != dest:
            raise ValueError("unexpected joint observer directory")
        copy.write_text(edit(copy.read_text()))

    for provider in (tls, quic):
        revise(provider / "app_engine_lab_meter.go", meter)
    revise(tls / "app_engine_lab_h2.go", lambda src: src + """
func AppEngineLabH2Unread(p any, n int) {
    labBufferSet("h2_receive_unread", p, n)
}
""")
    start = "handler := buildBridge("
    revise(edge / "main.go", lambda src: insert_once(src, start, """finishJoint, err := labJointStart(cfg.CreditDir)
    if err != nil { return err }
    defer finishJoint()
    """ + start))
    add(edge / "app_engine_joint.go", (HERE / "joint_edge.go.in").read_text(), "joint_edge.go")
    for path, apply, filename in (
        (tls.parents[1] / "net/http/internal/http2/pipe.go", receive_h2, "joint_pipe.go"),
        (quic / "receive_stream.go", receive_quic, "joint_receive.go"),
        (edge / "credits.go", credit, "joint_credit.go"),
        (edge / "bridge.go", lambda src: insert_once(
            src, "defer credit.close()", "defer credit.close()\n\t\t\tlabAttach(credit, req.ProtoMajor)"
        ), "joint_bridge.go"),
    ):
        add(path, apply(path.read_text()), filename)
