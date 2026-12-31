package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/http/httptrace"
	"net/url"
	"reflect"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestDeliveryCounterIsolation(t *testing.T) {
	backend := resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
		return &http.Response{Request: r, StatusCode: 200, Body: io.NopCloser(strings.NewReader("test"))}, nil
	})
	target := &url.URL{Scheme: "https", Host: "127.0.0.1:1"}
	bridge := newBridge(target, testGeneration, false, 0, backend)
	if (bridge.delivery != nil) != traceDelivery {
		t.Fatal("unexpected instrumentation")
	}
	if buildBridge(target, testGeneration, false, 0, backend, "nonempty", new(creditCounters)).delivery != nil {
		t.Fatal("cannot combine with receiver credits")
	}
	request := httptest.NewRequest("GET", "https://localhost/download", nil)
	request.RemoteAddr = "127.0.0.1:12345"
	w := httptest.NewRecorder()
	bridge.ServeHTTP(w, request)
	if w.Code != 200 || w.Body.String() != "test" || !w.Flushed {
		t.Fatal("streaming changed")
	}
	if traceDelivery {
		counters := bridge.delivery.counts()
		if counters["transfers"] != 1 || counters["verified_hybrid"] != 0 || counters["read_bytes"] != 4 ||
			counters["write_bytes"] != 4 || counters["writes"] != 1 || counters["flushes"] == 0 {
			t.Fatalf("missing events: %v", counters)
		}
	}
}

func TestDeliveryTrace(t *testing.T) {
	m := new(deliveryMeter)
	state := tls.ConnectionState{HandshakeComplete: true, Version: tls.VersionTLS13, CurveID: tls.X25519MLKEM768, VerifiedChains: [][]*x509.Certificate{{{}}}}
	transport := measuredPrivate{resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
		trace := httptrace.ContextClientTrace(r.Context())
		trace.ConnectStart("tcp", "private")
		trace.ConnectDone("tcp", "private", nil)
		trace.TLSHandshakeStart()
		// A real handshake crosses clock ticks. Two immediate callbacks
		// can legitimately be indistinguishable on the reference clock.
		time.Sleep(time.Millisecond)
		trace.TLSHandshakeDone(state, nil)
		trace.GotConn(httptrace.GotConnInfo{})
		return &http.Response{Request: r, TLS: &state, Body: io.NopCloser(strings.NewReader("private"))}, nil
	}), m}
	req := httptest.NewRequest("GET", "https://localhost/", nil)
	resp, err := transport.RoundTrip(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(resp.Body)
	if err != nil || string(b) != "private" || httptrace.ContextClientTrace(req.Context()) != nil {
		t.Fatal("bad read or leaked trace")
	}
	counts := m.counts()
	if counts["tls_ns"] == 0 {
		t.Fatal("missing handshake duration")
	}
	for key, value := range counts {
		switch key {
		case "tls_ns":
		case "transfers", "responses", "verified_hybrid", "dials", "tls_starts", "tls_ok", "reads", "reads_le_4096", "assigned_new":
			if value != 1 {
				t.Fatalf("bad %s", key)
			}
		case "read_bytes":
			if value != 7 {
				t.Fatal("wrong length")
			}
		default:
			if value != 0 {
				t.Fatalf("unexpected %s", key)
			}
		}
	}
	for _, edit := range []func(*tls.ConnectionState){
		func(s *tls.ConnectionState) { s.HandshakeComplete = false },
		func(s *tls.ConnectionState) { s.VerifiedChains = nil },
		func(s *tls.ConnectionState) { s.Version = tls.VersionTLS12 },
		func(s *tls.ConnectionState) { s.CurveID = tls.X25519 },
		func(s *tls.ConnectionState) { s.DidResume = true },
	} {
		invalid := state
		edit(&invalid)
		if verifiedPrivate(&invalid) {
			t.Fatal("false positive")
		}
	}
}

type failedOutput struct{ http.ResponseWriter }

func (failedOutput) Write([]byte) (int, error) { return 1, nil }
func (failedOutput) FlushError() error         { return io.ErrClosedPipe }

func TestDeliveryErrors(t *testing.T) {
	m := new(deliveryMeter)
	w := measuredWriter{failedOutput{httptest.NewRecorder()}, m}
	if n, err := w.Write([]byte("short")); n != 1 || err != nil {
		t.Fatal("write semantics")
	}
	if err := http.NewResponseController(w).Flush(); err != io.ErrClosedPipe {
		t.Fatal("flush semantics")
	}
	r := measuredRead{io.NopCloser(resourceReader(func([]byte) (int, error) { return 0, context.Canceled })), m}
	if _, err := r.Read(make([]byte, 1)); err != context.Canceled {
		t.Fatal("read semantics")
	}
	req := httptest.NewRequest("GET", "https://localhost/", nil)
	transport := measuredPrivate{resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
		trace := httptrace.ContextClientTrace(r.Context())
		trace.TLSHandshakeStart()
		trace.TLSHandshakeDone(tls.ConnectionState{}, context.Canceled)
		return nil, context.Canceled
	}), m}
	if _, err := transport.RoundTrip(req); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	got := map[string]uint64{}
	for k, v := range m.counts() {
		if v > 0 {
			got[k] = v
		}
	}
	want := map[string]uint64{"transfers": 1, "response_errors": 1, "read_errors": 1, "write_errors": 1, "writes": 1,
		"writes_le_4096": 1, "write_bytes": 1, "flushes": 1, "flush_errors": 1, "tls_starts": 1, "tls_errors": 1}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("counts %v", got)
	}
}

func TestDeliveryDialRacesAnIdleAssignment(t *testing.T) {
	m := new(deliveryMeter)
	for _, dialFirst := range []bool{true, false} {
		transport := measuredPrivate{resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
			trace := httptrace.ContextClientTrace(r.Context())
			if dialFirst {
				trace.ConnectStart("tcp", "private")
			}
			trace.GotConn(httptrace.GotConnInfo{Reused: true})
			if !dialFirst {
				trace.ConnectStart("tcp", "private")
			}
			trace.WroteRequest(httptrace.WroteRequestInfo{})
			return &http.Response{Body: http.NoBody}, nil
		}), m}
		_, err := transport.RoundTrip(httptest.NewRequest("GET", "https://localhost/", nil))
		if err != nil {
			t.Fatal(err)
		}
	}
	counts := m.counts()
	for _, k := range []string{"request_writes", "dials", "dial_with_reuse", "transport_reuse", "transfers"} {
		if counts[k] != 2 {
			t.Fatal(k, counts)
		}
	}
	if counts["assigned_new"] != 0 || counts["request_errors"] != 0 {
		t.Fatal(counts)
	}
}

func TestDeliveryPoolCanDialAndReuseForOneRequest(t *testing.T) {
	cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, 200, tls.X25519MLKEM768)
	cfg.TLSProfile = hybridRequired
	b, err := newBackendTransports(cfg, target)
	if err != nil {
		t.Fatal(err)
	}
	defer b.close()
	waiting, release := make(chan struct{}), make(chan struct{})
	unblock := sync.OnceFunc(func() { close(release) })
	defer unblock()
	dial := b.pooled.DialContext
	var dials atomic.Int32
	b.pooled.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
		c, e := dial(ctx, network, addr)
		if e == nil && dials.Add(1) == 2 {
			close(waiting)
			select {
			case <-release:
			case <-time.After(4 * time.Second):
				_ = c.Close()
				return nil, context.DeadlineExceeded
			}
		}
		return c, e
	}
	m := new(deliveryMeter)
	measured := measuredPrivate{b, m}
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "GET", target.String()+"/api/engine", nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set(contextHeader, "fixture")
	first, err := measured.RoundTrip(req)
	if err != nil {
		t.Fatal(err)
	}
	defer first.Body.Close()
	type result struct {
		r   *http.Response
		err error
	}
	done := make(chan result, 1)
	go func() { r, err := measured.RoundTrip(req.Clone(ctx)); done <- result{r, err} }()
	select {
	case <-waiting:
	case <-ctx.Done():
		t.Fatal("no second dial")
	}
	consume := func(r *http.Response) {
		t.Helper()
		data, err := io.ReadAll(r.Body)
		if err != nil || r.Body.Close() != nil || string(data) != "verified bridge" {
			t.Fatal("delivery failed")
		}
	}
	consume(first) // Return the first socket while the second dial is outstanding.
	select {
	case reply := <-done:
		if reply.err != nil {
			t.Fatal(reply.err)
		}
		consume(reply.r)
	case <-ctx.Done():
		t.Fatal("did not use available socket")
	}
	unblock()
	for m.handshakes.Load() < 2 && ctx.Err() == nil {
		time.Sleep(time.Millisecond)
	}
	c := m.counts()
	if c["transfers"] != 2 || c["request_writes"] != 2 || c["tls_ok"] != 2 || c["assigned_new"] != 1 ||
		c["transport_reuse"] != 1 || c["dial_with_reuse"] != 1 || c["dials"] != 2 || c["verified_hybrid"] != 2 {
		t.Fatal(c)
	}
}
