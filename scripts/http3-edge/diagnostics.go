package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"sync"
	"sync/atomic"
	"time"
)

// Keep only completed exchanges and fixed-label counters. No socket, request,
// credential, raw negotiated string or application data belongs in this ring.
type edgeDiagnostics struct {
	next   atomic.Uint64
	mu     sync.Mutex
	report diagnosticReport
	tail   [32]diagnosticTrace
}

type diagnosticReport struct {
	Schema    string            `json:"schema"`
	Completed uint64            `json:"completed"`
	Protocols map[string]uint64 `json:"protocols"`
	Outcomes  map[string]uint64 `json:"outcomes"`
	Pressure  struct {
		Connections   edgeGateSnapshot `json:"connections"`
		Exchanges     edgeGateSnapshot `json:"exchanges"`
		UploadWaits   uint64           `json:"upload_waits"`
		CreditInvalid uint64           `json:"credit_invalid"`
	} `json:"pressure"`
	Traces []diagnosticTrace `json:"traces"`
}

type diagnosticTrace struct {
	ConnectionID  uint64         `json:"connection_id"`
	StreamOrdinal uint64         `json:"stream_ordinal"`
	RequestID     *string        `json:"request_id"`
	Protocol      string         `json:"protocol"`
	Frontend      *diagnosticTLS `json:"frontend"`
	Backhaul      *diagnosticTLS `json:"backhaul"`
	Outcome       string         `json:"outcome"`
	DurationUS    int64          `json:"duration_us"`
}

type diagnosticTLS struct {
	Version string `json:"version"`
	ALPN    string `json:"alpn"`
	Cipher  string `json:"cipher"`
	Group   string `json:"group"`
	Resumed bool   `json:"resumed"`
}

func negotiatedTLS(state *tls.ConnectionState) *diagnosticTLS {
	if state == nil || !state.HandshakeComplete {
		return nil
	}
	facts := &diagnosticTLS{Version: "unknown", ALPN: "unknown", Cipher: "unknown", Group: "unknown", Resumed: state.DidResume}
	if state.Version == tls.VersionTLS13 {
		facts.Version = "TLS1.3"
	}
	switch state.NegotiatedProtocol {
	case "h3":
		facts.ALPN = "h3"
	case "h2":
		facts.ALPN = "h2"
	case "http/1.1":
		facts.ALPN = "http/1.1"
	case "":
		facts.ALPN = "none"
	}
	switch state.CipherSuite {
	case tls.TLS_AES_128_GCM_SHA256:
		facts.Cipher = "TLS_AES_128_GCM_SHA256"
	case tls.TLS_AES_256_GCM_SHA384:
		facts.Cipher = "TLS_AES_256_GCM_SHA384"
	case tls.TLS_CHACHA20_POLY1305_SHA256:
		facts.Cipher = "TLS_CHACHA20_POLY1305_SHA256"
	}
	// Never infer the group from policy or from a previous handshake.
	if !state.DidResume {
		switch state.CurveID {
		case tls.X25519MLKEM768, tls.X25519:
			facts.Group = state.CurveID.String()
		case tls.CurveP256:
			facts.Group = "P256"
		case tls.CurveP384:
			facts.Group = "P384"
		case tls.CurveP521:
			facts.Group = "P521"
		}
	}
	return facts
}

func newEdgeDiagnostics() *edgeDiagnostics {
	return &edgeDiagnostics{report: diagnosticReport{
		Schema:    "app-engine.edge.diagnostics.v1",
		Protocols: map[string]uint64{"http/1.1": 0, "h2": 0, "h3": 0, "unknown": 0},
		Outcomes:  map[string]uint64{"ok": 0, "rejected": 0, "busy": 0, "cancelled": 0, "error": 0},
	}}
}

type connectionKey struct{}
type observationKey struct{}
type diagnosticConnection struct {
	owner *edgeDiagnostics
	id    uint64
	next  atomic.Uint64
}

// The connection context owns these ordinals. They have no wire meaning
// and need no registry, even across QUIC path changes.
func (d *edgeDiagnostics) connection(ctx context.Context) context.Context {
	return context.WithValue(ctx, connectionKey{}, &diagnosticConnection{owner: d, id: d.next.Add(1)})
}

type observation struct {
	diagnosticTrace
	owner  *edgeDiagnostics
	start  time.Time
	result string
}

func beginObservation(r *http.Request) (*http.Request, *observation) {
	conn, _ := r.Context().Value(connectionKey{}).(*diagnosticConnection)
	if conn == nil {
		return r, nil
	}
	obs := &observation{owner: conn.owner, start: time.Now(), diagnosticTrace: diagnosticTrace{
		ConnectionID: conn.id, StreamOrdinal: conn.next.Add(1), Protocol: "unknown", Frontend: negotiatedTLS(r.TLS), Outcome: "error",
	}}
	switch {
	case r.ProtoMajor == 1 && r.ProtoMinor == 1:
		obs.Protocol = "http/1.1"
	case r.ProtoMajor == 2:
		obs.Protocol = "h2"
	case r.ProtoMajor == 3:
		obs.Protocol = "h3"
	}
	return r.WithContext(context.WithValue(r.Context(), observationKey{}, obs)), obs
}

func observationFor(r *http.Request) *observation {
	obs, _ := r.Context().Value(observationKey{}).(*observation)
	return obs
}

// A copy can terminate before EOF without a panic (notably under HTTP/3).
// Promote the status only after EOF and a normal return from ServeHTTP.
type observedBody struct {
	io.ReadCloser
	obs    *observation
	status int
}

func (body observedBody) Read(p []byte) (int, error) {
	n, err := body.ReadCloser.Read(p)
	if err == io.EOF {
		switch {
		case body.status >= 200 && body.status < 400:
			body.obs.result = "ok"
		case body.status >= 400 && body.status < 500:
			body.obs.result = "rejected"
		}
	}
	return n, err
}

// The final Read can return both bytes and EOF. Observe a failed final Write
// without changing edgeResponse's interface, Unwrap chain or return values.
type observedResponse struct {
	edgeResponse
	obs *observation
}

func (response observedResponse) Write(p []byte) (int, error) {
	n, err := response.edgeResponse.Write(p)
	if err != nil || n != len(p) {
		response.obs.result = "error"
	}
	return n, err
}

func (obs *observation) finish(ctx context.Context) {
	if ctx.Err() == context.Canceled {
		obs.Outcome = "cancelled"
	}
	obs.DurationUS = time.Since(obs.start).Microseconds()
	d := obs.owner
	d.mu.Lock()
	defer d.mu.Unlock()
	d.report.Protocols[obs.Protocol]++
	d.report.Outcomes[obs.Outcome]++
	d.tail[d.report.Completed%uint64(len(d.tail))] = obs.diagnosticTrace
	d.report.Completed++
}

// A forced drain can leave handlers unwinding. Freeze the counters and the
// completion-ordered tail together, and never hold the lock during stderr I/O.
func (d *edgeDiagnostics) write(out io.Writer, connections, exchanges *resourceGate, credits *creditCounters) {
	d.mu.Lock()
	report := d.report
	report.Pressure.Connections = connections.snapshot()
	report.Pressure.Exchanges = exchanges.snapshot()
	report.Pressure.UploadWaits = credits.uploadWaits.Load()
	report.Pressure.CreditInvalid = credits.invalid.Load()
	size := uint64(len(d.tail))
	n := min(report.Completed, size)
	report.Traces = make([]diagnosticTrace, n)
	for i := range n {
		report.Traces[i] = d.tail[(report.Completed-n+i)%size]
	}
	data, err := json.Marshal(report)
	d.mu.Unlock()
	if err != nil {
		return
	}
	// A full stderr pipe cannot hold up the owner. This is the sole optional
	// write at process exit. After the deadline a partial line must be ignored.
	done := make(chan struct{})
	go func() {
		defer close(done)
		fmt.Fprintf(out, "app-engine edge diagnostics %s\n", data)
	}()
	select {
	case <-done:
	case <-time.After(100 * time.Millisecond):
	}
}
