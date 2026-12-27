"""Add numeric monotonic spans to the pinned observer binaries only."""
from pathlib import Path

from build_overlay import edit_function, insert_once

HERE = Path(__file__).resolve().parent


def client(source):
    source = insert_once(source, "type event struct {", """type event struct {
    Dispatch *dispatchTrace `json:"dispatch_ns,omitempty"`""")
    source = insert_once(source, "type run struct {", "type run struct {\n\tepoch int64")
    source = insert_once(source, 'switch mode {\n\tcase "sustained":', """switch mode {
    case "sustained":
        r.epoch = dispatchEpoch(r.start)""")
    source = edit_function(source, "func (r *run) perform(", [
        ("defer func() {", """result.Dispatch, _ = parent.Value(dispatchKey{}).(*dispatchTrace)
        if result.Dispatch != nil { result.Dispatch.Start = stampNS() }
        defer func() {
            if result.Dispatch != nil { result.Dispatch.End = stampNS() }"""),
        ("response, err := l.client.Do(request)", """if result.Dispatch != nil { result.Dispatch.Send = stampNS() }
        response, err := l.client.Do(request)
        if result.Dispatch != nil { result.Dispatch.headers(response) }"""),
    ])
    return edit_function(source, "func (r *run) schedule(", [
        ("now := r.seconds()", "now := r.seconds()\n\t\tpoint := r.wake(offset)"),
        ('Outcome: "schedule_miss"', 'Outcome: "schedule_miss", Dispatch: point'),
        ('Outcome: "client_queue_full"', 'Outcome: "client_queue_full", Dispatch: point'),
        ("r.perform(context.Background(), l, op, nil)", "r.perform(tracedContext(point), l, op, nil)"),
    ])


def bridge(source):
    source = insert_once(source, "labAttach(credit, req.ProtoMajor)", """labAttach(credit, req.ProtoMajor)
            if measuring && strings.HasSuffix(req.URL.Path, "/proxy/events") &&
                strings.Contains(req.URL.RawQuery, "probe=resource-pressure-h") {
                credit.labSerial.Store(int32(req.ProtoMajor))
            }""")
    source = insert_once(source, "return &countedConn{Conn: conn, release: release}, nil",
                         "requestTCP.observe(conn)\n\t\t\treturn &countedConn{Conn: conn, release: release}, nil")
    source = insert_once(source, "budget := budgetFor(directory)", """budget := budgetFor(directory)
    measuring := labDispatchMode(directory)""")
    source = insert_once(source, "if req.Method == http.MethodConnect", """if measuring { req = traceRequest(req) }
        if req.Method == http.MethodConnect""")
    source = insert_once(source, "ModifyResponse: func(resp *http.Response) error {",
                         "ModifyResponse: func(resp *http.Response) error {\n\t\t\tif measuring { traceResponse(resp) }")
    return insert_once(source, "return t.fresh.RoundTrip(r)", "return t.fresh.RoundTrip(traceBackend(r))")


def extend(edge, overlay, dest, add):
    credits = Path(overlay[str(edge / "credits.go")])
    if credits.parent != dest:
        raise ValueError("unexpected credit overlay location")
    content = insert_once(credits.read_text(), "type exchangeCredit struct {",
                          "type exchangeCredit struct {\n\tlabSerial atomic.Int32")
    credits.write_text(insert_once(content, "x.closed = true",
                                   "x.closed = true\n\tif p := x.labSerial.Load(); p != 0 { markRelease(p) }"))
    config = edge / "config.go"
    add(config, insert_once(config.read_text(), "conn := tls.Client(raw, probe)",
                            "probeTCP.observe(raw)\n\tconn := tls.Client(raw, probe)"), "dispatch_config.go")
    source = Path(overlay[str(edge / "main.go")])
    if source.parent != dest:
        raise ValueError("unexpected edge overlay location")
    source.write_text(insert_once(source.read_text(), "func main() {", "func main() {\n\tdefer closeBodies()"))
    for folder, file, edit, template in (
        (edge, "bridge.go", bridge, "dispatch_edge.go"),
        (edge / "cmd/resource-client", "main.go", client, "dispatch_client.go"),
    ):
        target = Path(overlay[str(folder / file)])
        if target.parent != dest:
            raise ValueError("unexpected overlay location")
        target.write_text(edit(target.read_text()))
        add(folder / "lab_dispatch.go", (HERE / (template + ".in")).read_text(), template)
