"""Build overlays for lab-only byte counters against the pinned provider source."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
EDGE = HERE.parent / "http3-edge"


def go(*args):
    return subprocess.check_output(["go", *args], cwd=EDGE, text=True).strip()


def insert_once(text, anchor, replacement):
    if text.count(anchor) != 1:
        raise ValueError(f"provider or harness changed near {anchor!r}")
    return text.replace(anchor, replacement, 1)


def edit_function(text, signature, edits):
    start = text.index(signature)
    end = text.find("\nfunc ", start + len(signature))
    if end == -1:
        end = len(text)
    region = text[start:end]
    for anchor, replacement in edits:
        region = insert_once(region, anchor, replacement)
    return text[:start] + region + text[end:]


def tls_edits(text):
    for signature, edits in (
        ("func (c *Conn) readRecordOrCCS(", [
            ("expectChangeCipherSpec bool) error {", "expectChangeCipherSpec bool) error {\n\tdefer c.labTLSInput()"),
        ]),
        ("func (c *Conn) readFromUntil(", [("c.rawInput.Write(buf[:n])", "c.rawInput.Write(buf[:n])\n\t\tc.labTLSInput()")]),
        ("func (c *Conn) readHandshake(", [("data = c.hand.Next(4 + n)", "data = c.hand.Next(4 + n)\n\tc.labTLSInput()")]),
        ("func (c *Conn) Read(", [("n, _ := c.input.Read(b)", "n, _ := c.input.Read(b)\n\tc.labTLSInput()")]),
        ("func (c *Conn) write(data", [
            ("c.sendBuf = append(c.sendBuf, data...)", 'c.sendBuf = append(c.sendBuf, data...)\n\t\tc.labTLSOutput("batched_output", len(c.sendBuf))'),
            ("n, err := c.conn.Write(data)", 'c.labTLSOutput("record_write", len(data))\n\tn, err := c.conn.Write(data)\n\tc.labTLSOutput("record_write", 0)'),
        ]),
        ("func (c *Conn) flush()", [("c.sendBuf = nil", 'c.sendBuf = nil\n\tc.labTLSOutput("batched_output", 0)')]),
        ("func (c *Conn) Close()", [("// Interlock with Conn.Write above.", "// Interlock with Conn.Write above.\n\tdefer c.labTLSClosed()")]),
    ):
        text = edit_function(text, signature, edits)
    return text


def stream_edits(text):
    text = insert_once(text, "type SendStream struct {", "type SendStream struct {\n\tlabFlight int")
    for signature, edits in (
        ("func (s *SendStream) popStreamFrame(", [("s.numOutstandingFrames++", "s.numOutstandingFrames++\n\t\ts.labQUICFlight(len(f.Data))")]),
        ("func (s *SendStream) popRetransmissionFrame(", [
            ("s.numOutstandingFrames++", "s.numOutstandingFrames++\n\t\ts.labQUICFlight(len(f.Data))"),
            ("\n\ts.mutex.Unlock()\n\n\tif f == nil", "\n\ts.labQUICPending()\n\ts.mutex.Unlock()\n\n\tif f == nil"),
        ]),
        ("func (s *SendStream) returnFramesToPool()", [("s.retransmissionQueue = nil", "s.retransmissionQueue = nil\n\ts.labQUICPending()")]),
        ("func (s *SendStream) CancelWrite(", [("s.retransmissionQueue = retransmissionQueue", "s.retransmissionQueue = retransmissionQueue\n\t\t\ts.labQUICPending()")]),
        ("func (s *SendStream) closeForShutdown(", [("s.mutex.Unlock()", 's.labQUICFlight(-s.labFlight)\n\tlabBufferSet("stream_retransmit", s, 0)\n\ts.mutex.Unlock()')]),
        ("func (s *sendStreamAckHandler) OnAcked(", [("sf.PutBack()\n\n\ts.mutex.Lock()", "bytes := len(sf.Data)\n\tsf.PutBack()\n\n\ts.mutex.Lock()\n\t(*SendStream)(s).labQUICFlight(-min(bytes, s.labFlight))")]),
        ("func (s *sendStreamAckHandler) OnLost(", [
            ("s.mutex.Lock()", "s.mutex.Lock()\n\t(*SendStream)(s).labQUICFlight(-min(len(sf.Data), s.labFlight))"),
            ("append(s.retransmissionQueue, sf)", "append(s.retransmissionQueue, sf)\n\t(*SendStream)(s).labQUICPending()"),
        ]),
    ):
        text = edit_function(text, signature, edits)
    return text


def crypto_edits(text):
    text = text.replace("s.writeBuf = append(s.writeBuf, p...)", "s.writeBuf = append(s.writeBuf, p...)\n\ts.labQUICCrypto()")
    for signature, edits in (
        ("func (s *baseCryptoStream) popFrame(", [("\n\tif f == nil {\n\t\treturn ackhandler", "\n\ts.labQUICCrypto()\n\tif f == nil {\n\t\treturn ackhandler")]),
        ("func (s *cryptoStreamAckHandler) OnLost(", [("append(s.retransmissions, f.(*wire.CryptoFrame))", "append(s.retransmissions, f.(*wire.CryptoFrame))\n\t(*baseCryptoStream)(s).labQUICCrypto()")]),
    ):
        text = edit_function(text, signature, edits)
    return text


def crypto_manager_edits(text):
    return edit_function(text, "func (m *cryptoStreamManager) Drop(", [
        ("m.initialStream = nil", "if m.initialStream != nil {\n\t\t\tm.initialStream.baseCryptoStream.labQUICCryptoClear()\n\t\t}\n\t\tm.initialStream = nil"),
        ("m.handshakeStream = nil", "if m.handshakeStream != nil {\n\t\t\tm.handshakeStream.baseCryptoStream.labQUICCryptoClear()\n\t\t}\n\t\tm.handshakeStream = nil"),
    ])


def connection_edits(text):
    return edit_function(text, "func (c *Conn) run()", [
        ("defer c.receivedPackets.Clear()", "defer c.receivedPackets.Clear()\n\tdefer c.cryptoStreamManager.labQUICCryptoClear()"),
    ])


def create_overlay(destination, *, queues=False, joint=False, dispatch=False, changes=False):
    if changes and not dispatch:
        raise ValueError("change accounting requires the isolated dispatch overlay")
    if dispatch and not joint:
        raise ValueError("dispatch timing requires the joint observer")
    if joint and not queues:
        raise ValueError('joint observer requires the queue instrumentation')
    version = go("env", "GOVERSION")
    revision = go("list", "-m", "-f", "{{.Version}}", "github.com/quic-go/quic-go")
    if (version, revision) != ("go1.27.2", "v0.67.0"):
        raise ValueError(f"unsupported provider versions: {version}, {revision}")
    tls = Path(go("env", "GOROOT")) / "src/crypto/tls"
    pinned_quic = Path(go("env", "GOMODCACHE")) / f"github.com/quic-go/quic-go@{revision}"
    quic = destination / "quic-go"
    if not quic.exists():
        shutil.copytree(pinned_quic, quic)
    modfile = destination / "lab.mod"
    shutil.copyfile(EDGE / "go.mod", modfile)
    shutil.copyfile(EDGE / "go.sum", destination / "lab.sum")
    go("mod", "edit", f"-modfile={modfile}", f"-replace=github.com/quic-go/quic-go={quic}")
    overlay = {}

    def add(path, contents, name):
        copy = destination / name
        copy.write_text(contents)
        overlay[str(path)] = str(copy)

    template = (HERE / "meter.go.in").read_text()
    for package, provider in (("tls", tls), ("quic", quic)):
        meter = template.replace("PACKAGE_NAME", package)
        add(provider / "app_engine_lab_meter.go", meter, f"{package}_meter.go")
        helper = (HERE / f"{package}.go.in").read_text()
        add(provider / "app_engine_lab_observer.go", helper, f"{package}_observer.go")
    for source, patch in (
        (tls / "conn.go", tls_edits),
        (quic / "send_stream.go", stream_edits),
        (quic / "crypto_stream.go", crypto_edits),
        (quic / "crypto_stream_manager.go", crypto_manager_edits),
        (quic / "connection.go", connection_edits),
    ):
        add(source, patch(source.read_text()), source.name)
    for source, name in ((EDGE / "main.go", "edge_main.go"), (EDGE / "cmd/resource-client/main.go", "client_main.go")):
        patched = insert_once(source.read_text(), "func main() {", "func main() {\n\tdefer tls.AppEngineLabBufferReport()\n\tdefer quic.AppEngineLabBufferReport()")
        add(source, patched, name)
    if queues:
        from queue_overlay import extend

        extend(tls, quic, overlay, destination, add)
    if joint:
        import joint_overlay

        joint_overlay.extend(EDGE, tls, quic, overlay, destination, add)
    if dispatch:
        import dispatch_overlay

        dispatch_overlay.extend(EDGE, overlay, destination, add)
    if changes:
        import changes_overlay

        changes_overlay.extend(EDGE, tls, quic, overlay, destination, add)
    path = destination / "overlay.json"
    path.write_text(json.dumps({"Replace": overlay}, indent=2) + "\n")
    print(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--queues", action="store_true", help="observe the additional public send queues")
    parser.add_argument("--joint", action="store_true", help="observe live queues before and after kernel reads")
    parser.add_argument("--dispatch", action="store_true", help="measure the isolated short and upload paths")
    parser.add_argument("--changes", action="store_true", help="include isolated queue change accounting")
    args = parser.parse_args()
    root = args.destination.resolve()
    root.mkdir(parents=True, exist_ok=True)
    os.environ.update(GOPROXY="off", GOSUMDB="off")
    create_overlay(root, queues=args.queues, joint=args.joint, dispatch=args.dispatch, changes=args.changes)
