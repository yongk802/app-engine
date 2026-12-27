"""Optional read-only send-path observations for the pinned Linux pressure lab."""
from pathlib import Path

from build_overlay import edit_function, insert_once

HERE = Path(__file__).resolve().parent
# The internal HTTP/2 package already imports crypto/tls. Keep changes
# inside the pinned build and reuse its periodic export without another
# writer to the engine diagnostic stream.
H2_HELPERS = """
package tls

func AppEngineLabHandler(stream any, n int) {
    labBufferSet("h2_data_handler", stream, n)
}

func AppEngineLabScheduled(stream any, n int) {
    if n < 0 { panic("negative lab HTTP/2 queue") }
    labBufferSet("h2_data_scheduled", stream, n)
}
"""


def http2(text):
    text = insert_once(text, "type stream struct {", "type stream struct {\n\tlabScheduled int")
    signature = "func (sc *serverConn) writeDataFromHandler(stream *stream, data []byte, endStream bool) error {"
    text = insert_once(text, signature, signature + """
    tls.AppEngineLabHandler(stream, len(data))
    defer tls.AppEngineLabHandler(stream, 0)""")
    # DATA can be split by the scheduler. Only subtract the selected
    # fragment, and retire an unsent tail on the stream close path.
    text = insert_once(text, "sc.writeSched.Push(wr)", """if n := wr.DataSize(); n > 0 {
            wr.stream.labScheduled += n
            tls.AppEngineLabScheduled(wr.stream, wr.stream.labScheduled)
        }
        sc.writeSched.Push(wr)""")
    anchor = "if wr, ok := sc.writeSched.Pop(); ok {"
    text = insert_once(text, anchor, anchor + """
                if n := wr.DataSize(); n > 0 {
                    wr.stream.labScheduled -= n
                    tls.AppEngineLabScheduled(wr.stream, wr.stream.labScheduled)
                }""")
    anchor = "sc.writeSched.CloseStream(st.id)"
    return insert_once(text, anchor, anchor + """
    st.labScheduled = 0
    tls.AppEngineLabScheduled(st, 0)""")


def datagrams(text):
    text = insert_once(text, "type sendQueue struct {", "type sendQueue struct {\n\tlabWire labWireQueue")
    text = edit_function(text, "func (h *sendQueue) Send(", [
        ("ecn protocol.ECN) {", "ecn protocol.ECN) {\n\tsize := len(p.Data)\n\th.labWire.add(size)"),
        ("case <-h.runStopped:", "case <-h.runStopped:\n\t\th.labWire.add(-size)"),
    ])
    write = "h.conn.Write(e.buf.Data, e.gsoSize, e.ecn)"
    return insert_once(text, f"if err := {write}; err != nil {{",
                       f"labErr := {write}\n\t\t\th.labWire.add(-len(e.buf.Data))\n\t\t\tif err := labErr; err != nil {{")


def streams(text):
    # Apply after the earlier ACK and retransmission observer. Capture
    # p before a small write can move into nextFrame and return. Refresh
    # both when the connection pops a frame and on partial writes.
    for signature, edits in (
        ("func (s *SendStream) tryWriteAll(", [
            ("defer s.mutex.Unlock()", "defer s.mutex.Unlock()\n\tdefer s.labSendQueues()"),
        ]),
        ("func (s *SendStream) write(", [
            ("s.dataForWriting = p", "s.dataForWriting = p\n\ts.labSendQueues()"),
            ("s.writeLimiter = nil", "s.labSendQueues()\n\t\ts.writeLimiter = nil"),
            ("\n\t\ts.mutex.Unlock()\n\t\tif !notifiedSender", "\n\t\ts.labSendQueues()\n\t\ts.mutex.Unlock()\n\t\tif !notifiedSender"),
        ]),
        ("func (s *SendStream) returnFramesToPool(", [
            ("s.nextFrameReserved = false", "s.nextFrameReserved = false\n\ts.labSendQueues()"),
        ]),
        ("func (s *SendStream) CancelWrite(", [
            ("\n\ts.mutex.Unlock()\n\n\ts.signalWrite()", "\n\ts.labSendQueues()\n\ts.mutex.Unlock()\n\n\ts.signalWrite()"),
        ]),
    ):
        text = edit_function(text, signature, edits)
    return text


def quic_helper(text):
    text = insert_once(text, 'labBufferSet("stream_retransmit", s, bytes)',
                       'labBufferSet("stream_retransmit", s, bytes)\n\ts.labSendQueues()')
    return insert_once(text, 'labBufferSet("stream_sent_awaiting_ack_or_loss", s, s.labFlight)',
                       'labBufferSet("stream_sent_awaiting_ack_or_loss", s, s.labFlight)\n\ts.labSendQueues()')


def http3(text):
    text = insert_once(text, '"github.com/quic-go/qpack"', '"github.com/quic-go/qpack"\n\t"github.com/quic-go/quic-go"')
    for expr in ("append(w.smallResponseBuf, p...)", "w.smallResponseBuf[n:]", "nil"):
        anchor = "w.smallResponseBuf = " + expr
        text = insert_once(text, anchor, anchor + "\n\t\tquic.AppEngineLabH3Small(w, len(w.smallResponseBuf))")
    return text


def http3_server(text):
    for call in ('hstr, conn, req.Method', 'str, c.rawConn, ""'):
        anchor = f"r := newResponseWriter({call}, c.logger)"
        text = insert_once(text, anchor, anchor + "\n\tdefer quic.AppEngineLabH3Small(r, 0)")
    return text


def extend(tls, quic, replacements, destination, add):
    def revise(path, edit):
        scratch = Path(replacements[str(path)])
        if scratch.parent != destination:
            raise ValueError("unexpected overlay directory")
        scratch.write_text(edit(scratch.read_text()))

    revise(quic / "send_stream.go", streams)
    revise(quic / "app_engine_lab_observer.go", quic_helper)
    add(tls / "app_engine_lab_h2.go", H2_HELPERS, "h2_lab.go")
    add(quic / "app_engine_lab_senders.go", (HERE / "send_queues.go.in").read_text(), "send_queues.go")
    for source, patch, label in (
        (quic / "send_queue.go", datagrams, "quic_datagrams.go"),
        (quic / "http3/response_writer.go", http3, "http3_writer.go"),
        (quic / "http3/server_conn.go", http3_server, "http3_server.go"),
        (tls.parents[1] / "net/http/internal/http2/server.go", http2, "http2_server.go"),
    ):
        add(source, patch(source.read_text()), label)
