package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	"github.com/quic-go/quic-go/http3"
)

func TestDiagnosticsBootstrap(t *testing.T) {
	for _, tc := range []struct {
		field          string
		enabled, valid bool
	}{
		{"", false, true},
		{",\"diagnostics\":false", false, true},
		{",\"diagnostics\":true", true, true},
		{",\"diagnostics\":\"true\"", false, false},
	} {
		frame := fmt.Sprintf("{\"version\":1,\"generation\":%q,\"listen\":\"127.0.0.1:0\",\"upstream\":\"https://127.0.0.1:42181\"%s}\n", testGeneration, tc.field)
		cfg, _, err := readConfig(bufio.NewReader(strings.NewReader(frame)))
		if (err == nil) != tc.valid || cfg.Diagnostics != tc.enabled {
			t.Fatalf("unexpected diagnostics handling for %q: %v", tc.field, err)
		}
	}
}

func diagnosticRequest(ctx context.Context) *http.Request {
	r := httptest.NewRequestWithContext(ctx, "GET", "https://private.invalid/secret-path?secret-query", nil)
	r.RemoteAddr = "127.0.0.2:40123"
	r.Header.Set(contextHeader, testGeneration)
	r.Header.Set("X-Request-Id", testGeneration)
	r.Header.Set("Authorization", "Bearer secret-token")
	r.ProtoMajor, r.ProtoMinor = 2, 0
	r.TLS = &tls.ConnectionState{HandshakeComplete: true, Version: tls.VersionTLS13, NegotiatedProtocol: "h2", CipherSuite: tls.TLS_CHACHA20_POLY1305_SHA256, CurveID: tls.X25519MLKEM768, ServerName: "secret-sni"}
	return r
}

func TestDiagnosticsFiniteTLSFacts(t *testing.T) {
	if negotiatedTLS(nil) != nil || negotiatedTLS(&tls.ConnectionState{}) != nil {
		t.Fatal("absent or incomplete handshake yielded negotiation facts")
	}
	for _, suite := range []uint16{tls.TLS_AES_128_GCM_SHA256, tls.TLS_AES_256_GCM_SHA384, tls.TLS_CHACHA20_POLY1305_SHA256} {
		state := tls.ConnectionState{HandshakeComplete: true, CipherSuite: suite, CurveID: tls.X25519}
		facts := negotiatedTLS(&state)
		if facts.Cipher != tls.CipherSuiteName(suite) || facts.ALPN != "none" || facts.Version != "unknown" || facts.Group != "X25519" {
			t.Fatal("incorrect TLS labels")
		}
		state.DidResume = true
		if negotiatedTLS(&state).Group != "unknown" {
			t.Fatal("resumption inferred a fresh group")
		}
	}
}

func TestDiagnosticsBridgeIdentityAndOutcome(t *testing.T) {
	d := newEdgeDiagnostics()
	conn := d.connection(t.Context())
	cancelled, cancel := context.WithCancel(conn)
	defer cancel()
	var ids []string
	backend := resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
		raw, err := base64.RawURLEncoding.DecodeString(r.Header.Get(contextHeader))
		var envelope bridgeContext
		if err != nil || json.Unmarshal(raw, &envelope) != nil || !isHex128(envelope.RequestID) || envelope.RequestID == testGeneration {
			t.Fatal("bridge did not assign its own request ID")
		}
		ids = append(ids, envelope.RequestID)
		status := http.StatusOK
		switch len(ids) {
		case 2:
			cancel()
			return nil, errors.New("secret-closed")
		case 3:
			return nil, context.Canceled // no cancellation of frontend
		case 4:
			status = http.StatusForbidden
		case 5:
			status = http.StatusServiceUnavailable // independent of edge pressure
		}
		return &http.Response{Request: r, StatusCode: status, Body: io.NopCloser(strings.NewReader("secret-body")), TLS: &tls.ConnectionState{
			HandshakeComplete: true, Version: tls.VersionTLS13, NegotiatedProtocol: "secret-alpn", CipherSuite: 0xfefe, CurveID: 0, DidResume: true,
		}}, nil
	})
	bridge := newBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 0, backend)
	bridge.exchanges.limit = 1
	for _, tc := range []struct {
		req    *http.Request
		status int
	}{
		{diagnosticRequest(conn), 200},
		{diagnosticRequest(cancelled), 502},
		{diagnosticRequest(conn), 502},
		{diagnosticRequest(conn), 403},
		{diagnosticRequest(conn), 503},
	} {
		w := httptest.NewRecorder()
		bridge.ServeHTTP(w, tc.req)
		if w.Code != tc.status {
			t.Fatalf("changed status %d, want %d", w.Code, tc.status)
		}
	}
	if !bridge.exchanges.acquire() {
		t.Fatal("exchange did not drain")
	}
	w := httptest.NewRecorder()
	bridge.ServeHTTP(w, diagnosticRequest(conn))
	bridge.exchanges.release()
	if w.Code != 503 {
		t.Fatal("exchange limit did not refuse")
	}
	bad := diagnosticRequest(d.connection(t.Context()))
	bad.Method = http.MethodConnect
	bridge.ServeHTTP(httptest.NewRecorder(), bad)
	credits := new(creditCounters)
	credits.uploadWaits.Add(9)
	credits.invalid.Add(2)
	line := string(d.line(&resourceGate{limit: maxFrontendConnections}, bridge.exchanges, credits))
	for _, secret := range []string{"secret-", testGeneration, "private.invalid", "127.0.0.2", "Bearer", "canceled"} {
		if strings.Contains(line, secret) {
			t.Fatalf("diagnostics leaked %q", secret)
		}
	}
	report := parseDiagnostics(t, line)
	if report.Completed != 7 || report.Protocols["h2"] != 7 || len(report.Traces) != 7 || len(ids) != 5 ||
		report.Pressure.Exchanges.Refused != 1 || report.Pressure.Exchanges.Peak != 1 || report.Pressure.UploadWaits != 9 || report.Pressure.CreditInvalid != 2 {
		t.Fatal("incorrect accounting")
	}
	for i, want := range []string{"ok", "cancelled", "error", "rejected", "error", "busy", "rejected"} {
		tr := report.Traces[i]
		if tr.Outcome != want || tr.ConnectionID != uint64(1+i/6) || tr.StreamOrdinal != uint64(1+i%6) ||
			(i < len(ids) && (tr.RequestID == nil || *tr.RequestID != ids[i])) || (i >= len(ids) && tr.RequestID != nil) {
			t.Fatalf("trace %d did not preserve request identity or outcome", i)
		}
	}
	first := report.Traces[0]
	if first.Frontend == nil || first.Frontend.Cipher != "TLS_CHACHA20_POLY1305_SHA256" || first.Frontend.Group != "X25519MLKEM768" ||
		first.Backhaul == nil || !first.Backhaul.Resumed || first.Backhaul.Group != "unknown" || first.Backhaul.Cipher != "unknown" || first.Backhaul.ALPN != "unknown" {
		t.Fatal("incorrect negotiation metadata")
	}
}

type interruptedWriter struct{ *httptest.ResponseRecorder }

func (w interruptedWriter) Write([]byte) (int, error) { return 0, io.ErrClosedPipe }

func TestDiagnosticsInterruptedCopy(t *testing.T) {
	// Like quic-go, this fixture does not set net/http.ServerContextKey.
	// ReverseProxy can return normally after a read or write error.
	d := newEdgeDiagnostics()
	conn := d.connection(t.Context())
	for _, test := range []struct {
		name   string
		end    error
		writer http.ResponseWriter
	}{
		{"read failure", io.ErrUnexpectedEOF, httptest.NewRecorder()},
		{"write failure on final chunk", io.EOF, interruptedWriter{httptest.NewRecorder()}},
	} {
		t.Run(test.name, func(t *testing.T) {
			bridge := newBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 0, resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
				body := resourceReader(func(p []byte) (int, error) { return copy(p, "secret"), test.end })
				return &http.Response{Request: r, StatusCode: 200, Body: io.NopCloser(body)}, nil
			}))
			bridge.ServeHTTP(test.writer, diagnosticRequest(conn))
			report := parseDiagnostics(t, string(d.line(&resourceGate{}, bridge.exchanges, new(creditCounters))))
			if report.Outcomes["error"] != report.Completed || report.Completed == 0 {
				t.Fatal("incomplete response counted as delivered")
			}
		})
	}
}

func parseDiagnostics(t *testing.T, line string) diagnosticReport {
	t.Helper()
	data, ok := strings.CutPrefix(line, "app-engine edge diagnostics ")
	var report diagnosticReport
	if !ok || strings.Count(line, "\n") != 1 || len(line) > 32<<10 || json.Unmarshal([]byte(data), &report) != nil || report.Schema != "app-engine.edge.diagnostics.v1" ||
		report.Traces == nil || len(report.Protocols) != 4 || len(report.Outcomes) != 5 {
		t.Fatal("bad diagnostics line or schema")
	}
	return report
}

func TestDiagnosticsBoundedTail(t *testing.T) {
	d := newEdgeDiagnostics()
	conn := d.connection(t.Context())
	connections := &resourceGate{limit: maxFrontendConnections}
	bridge := newBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 0, resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
		return &http.Response{Request: r, StatusCode: 200, Body: http.NoBody, TLS: r.TLS}, nil
	}))
	request := func() { bridge.ServeHTTP(httptest.NewRecorder(), diagnosticRequest(conn)) }
	var group sync.WaitGroup
	for range 4 {
		group.Go(request)
	}
	group.Wait()
	for range 36 {
		request()
	}
	report := parseDiagnostics(t, string(d.line(connections, bridge.exchanges, new(creditCounters))))
	if report.Completed != 40 || len(report.Traces) != 32 || report.Outcomes["ok"] != 40 || report.Protocols["h2"] != 40 {
		t.Fatal("bounded tail did not preserve totals")
	}
	for i, tr := range report.Traces {
		if tr.ConnectionID != 1 || tr.StreamOrdinal != uint64(i+9) {
			t.Fatalf("wrong completion order at %d", i)
		}
	}
}

func TestDiagnosticsSharedDeadline(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		reader, writer := io.Pipe()
		defer reader.Close()
		defer writer.Close()
		done := make(chan struct{})
		start := time.Now()
		go func() {
			defer close(done)
			writeShutdownReports(writer, []byte("resources"), []byte("diagnostics"))
		}()
		// Spend most of the shared budget on the first line.
		time.Sleep(75 * time.Millisecond)
		var buf [32]byte
		if n, err := reader.Read(buf[:]); err != nil || string(buf[:n]) != "resources" {
			t.Fatal("resources were not written first")
		}
		<-done
		if elapsed := time.Since(start); elapsed != 100*time.Millisecond {
			t.Fatalf("second line exceeded the shared budget: %s", elapsed)
		}
	})
}

func TestDiagnosticsBlockedPipe(t *testing.T) {
	for _, mode := range []string{"off", "enabled", "after-resources"} {
		t.Run(mode, func(t *testing.T) {
			cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK)
			cfg.Diagnostics = mode != "off"
			ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
			defer cancel()
			in, ready := io.Pipe()
			defer in.Close()
			reader, reports := io.Pipe()
			defer reader.Close()
			defer reports.Close()
			done := make(chan error, 1)
			go func() {
				defer ready.Close()
				done <- runWithReports(ctx, cfg, target, ready, reports)
			}()
			var msg readyMessage
			if err := json.NewDecoder(in).Decode(&msg); err != nil || msg.State != "ready" {
				t.Fatalf("no readiness: %v", err)
			}
			cancel()
			if mode == "after-resources" {
				watchdog := time.AfterFunc(time.Second, func() { _ = reader.Close() })
				line, err := bufio.NewReader(reader).ReadString('\n')
				if !watchdog.Stop() || err != nil || !strings.HasPrefix(line, "app-engine edge resources ") {
					t.Fatalf("expected resources first: %v", err)
				}
			}
			select {
			case err := <-done:
				if err != nil {
					t.Fatal(err)
				}
			case <-time.After(time.Second):
				t.Fatal("unread reports blocked edge shutdown")
			}
		})
	}
}

func BenchmarkEdgeDiagnostics(b *testing.B) {
	for _, mode := range []string{"off", "on"} {
		b.Run(mode, func(b *testing.B) {
			ctx := b.Context()
			if mode == "on" {
				ctx = newEdgeDiagnostics().connection(ctx)
			}
			r := diagnosticRequest(ctx)
			backend := resourceRoundTripper(func(req *http.Request) (*http.Response, error) {
				return &http.Response{Request: req, StatusCode: 200, Body: http.NoBody, TLS: req.TLS}, nil
			})
			bridge := newBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 0, backend)
			b.ReportAllocs()
			for b.Loop() {
				bridge.ServeHTTP(httptest.NewRecorder(), r)
			}
		})
	}
}

type discardDiagnostics struct {
	out      io.Writer
	failures int
}

func (w *discardDiagnostics) Write(p []byte) (int, error) {
	if bytes.HasPrefix(p, []byte("app-engine edge diagnostics ")) {
		w.failures++
		return 0, io.ErrClosedPipe
	}
	if w.failures > 0 {
		return 0, io.ErrClosedPipe
	}
	return w.out.Write(p)
}

func TestDiagnosticsGracefulShutdown(t *testing.T) {
	for _, mode := range []string{"off", "empty", "protocols", "failed-report"} {
		t.Run(mode, func(t *testing.T) {
			cfg, target, trust := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK)
			cfg.Diagnostics = mode != "off"
			cfg.TLSProfile = hybridRequired
			ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
			defer cancel()
			in, out := io.Pipe()
			defer in.Close()
			var logs bytes.Buffer
			var reports io.Writer = &logs
			broken := &discardDiagnostics{out: &logs}
			if mode == "failed-report" {
				reports = broken
			}
			done := make(chan error, 1)
			go func() { defer out.Close(); done <- runWithReports(ctx, cfg, target, out, reports) }()
			var ready readyMessage
			if err := json.NewDecoder(in).Decode(&ready); err != nil || ready.State != "ready" {
				t.Fatalf("no readiness: %v", err)
			}
			if mode == "protocols" {
				for _, protocol := range []string{"http/1.1", "h2", "h3"} {
					protos := new(http.Protocols)
					protos.SetHTTP1(protocol == "http/1.1")
					protos.SetHTTP2(protocol == "h2")
					settings := trust.Clone()
					settings.NextProtos = []string{protocol}
					var transport http.RoundTripper = &http.Transport{Protocols: protos, TLSClientConfig: settings}
					if protocol == "h3" {
						h3 := &http3.Transport{TLSClientConfig: settings}
						defer h3.Close()
						transport = h3
					}
					client := &http.Client{Transport: transport, Timeout: time.Second * 2}
					defer client.CloseIdleConnections()
					for range 2 {
						resp, err := client.Get(fmt.Sprintf("https://127.0.0.1:%d/api/engine", ready.Port))
						if err != nil {
							t.Fatal(err)
						}
						_, err = io.Copy(io.Discard, resp.Body)
						resp.Body.Close()
						if err != nil || resp.StatusCode != 200 || resp.TLS.NegotiatedProtocol != protocol {
							t.Fatalf("unexpected %s exchange", protocol)
						}
					}
				}
			}
			cancel()
			if err := <-done; err != nil {
				t.Fatal(err)
			}
			var line string
			resources := 0
			for output := range strings.Lines(logs.String()) {
				if strings.HasPrefix(output, "app-engine edge resources ") {
					resources++
				} else {
					line += output
				}
			}
			if resources != 1 || !strings.HasPrefix(logs.String(), "app-engine edge resources ") || (mode == "off" && line != "") {
				t.Fatal("unexpected shutdown output")
			}
			if mode == "failed-report" {
				if broken.failures != 1 {
					t.Fatal("optional report should be attempted only once")
				}
				return
			}
			if mode == "off" {
				return
			}
			report := parseDiagnostics(t, line)
			if mode == "empty" {
				if report.Completed != 0 || len(report.Traces) != 0 {
					t.Fatal("readiness probe entered diagnostics")
				}
				return
			}
			if report.Completed != 6 || len(report.Traces) != 6 || report.Outcomes["ok"] != 6 {
				t.Fatal("missing live exchanges")
			}
			// Multiplexed handlers can complete out of request order.
			seen := map[[2]uint64]bool{}
			for i, tr := range report.Traces {
				conn := map[string]uint64{"http/1.1": 1, "h2": 2, "h3": 3}[tr.Protocol]
				key := [2]uint64{tr.ConnectionID, tr.StreamOrdinal}
				if report.Protocols[tr.Protocol] != 2 || tr.Frontend == nil || tr.Frontend.ALPN != tr.Protocol || tr.Frontend.Version != "TLS1.3" ||
					tr.Frontend.Group != "X25519MLKEM768" || tr.Frontend.Resumed || tr.Backhaul == nil || tr.Backhaul.Group != "X25519MLKEM768" ||
					tr.ConnectionID != conn || conn == 0 || tr.StreamOrdinal < 1 || tr.StreamOrdinal > 2 || seen[key] || tr.RequestID == nil || !isHex128(*tr.RequestID) {
					t.Fatalf("incorrect live %s metadata at %d", tr.Protocol, i)
				}
				seen[key] = true
			}
		})
	}
}
