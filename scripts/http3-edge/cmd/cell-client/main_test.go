package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const identity = `{"name":"app-engine","version":"0.3.6"}`

func options(proto, mode, workload string) []string {
	args := []string{"--port", "8100", "--protocol", proto, "--mode", mode, "--workload", workload, "--workers", "4", "--requests", "9"}
	if proto != "plain" {
		args = append(args, "--ca", "fixture.pem")
	}
	if workload == "small_json" {
		args = append(args, "--version", "0.3.6")
	}
	return args
}

func fixture(t *testing.T, proto, mode, workload string) cell {
	t.Helper()
	c, ok := parse(options(proto, mode, workload))
	if !ok {
		t.Fatal("rejected fixture")
	}
	return c
}

func TestFixedFixture(t *testing.T) {
	for _, tc := range []struct {
		work, url string
		payload   []byte
	}{
		{"small_json", "localhost:8100/api/engine", []byte(identity)},
		{"large_json", "transport-benchmark.localhost:8100/apps/transport-benchmark/payload.json", []byte(`{"data":"` + strings.Repeat("x", 1048576-11) + `"}`)},
		{"file_download", "transport-benchmark.localhost:8100/apps/transport-benchmark/download.bin", bytes.Repeat([]byte{0xa5}, 1048576)},
	} {
		c := fixture(t, "h2", "warm", tc.work)
		if c.url != "https://"+tc.url || c.target != "127.0.0.1:8100" || !bytes.Equal(c.payload, tc.payload) {
			t.Fatalf("wrong fixture %s", tc.work)
		}
	}
	for _, bad := range [][]string{
		{"--port", "80"}, {"--port", "65536"}, {"--port", "other:9000"}, {"--protocol", "h3"},
		{"--workers", "2"}, {"--requests", "3"}, {"--requests", "10001"}, {"--mode", "both"},
		{"--version", ""}, {"--version", "1.2.3/private"}, {"--workload", "unknown"},
		{"--ca", "extra"}, {"--host", "other"}, {"ignored"},
	} {
		if _, ok := parse(append(options("plain", "warm", "small_json"), bad...)); ok {
			t.Fatal("accepted", bad)
		}
	}
	if _, ok := parse([]string{"--port", "8100", "--protocol", "h2", "--mode", "fresh", "--workers", "1", "--requests", "1", "--workload", "large_json"}); ok {
		t.Fatal("missing CA")
	}
}

func TestTransportPolicy(t *testing.T) {
	for _, protocol := range []string{"plain", "h1", "h2"} {
		c := fixture(t, protocol, "fresh", "large_json")
		pool := x509.NewCertPool()
		dials := 0
		tr := c.transport(pool, func(_ context.Context, network, addr string) (net.Conn, error) {
			dials++
			if network != "tcp4" || addr != "127.0.0.1:8100" {
				t.Fatal("non-loopback dial")
			}
			return nil, errors.New("offline")
		})
		if tr.Proxy != nil || !tr.DisableCompression || tr.MaxConnsPerHost != 1 || tr.Protocols.HTTP2() != (protocol == "h2") || tr.Protocols.HTTP1() != (protocol != "h2") {
			t.Fatal("protocol not confined")
		}
		if protocol != "plain" {
			p := tr.TLSClientConfig
			if p.RootCAs != pool || p.InsecureSkipVerify || p.ServerName != "transport-benchmark.localhost" ||
				p.ClientSessionCache != nil || p.MinVersion != tls.VersionTLS13 || p.MaxVersion != tls.VersionTLS13 ||
				len(p.CurvePreferences) != 1 || p.CurvePreferences[0] != tls.X25519MLKEM768 ||
				len(p.NextProtos) != 1 || p.NextProtos[0] != c.alpn || p.VerifyConnection == nil {
				t.Fatal("TLS not confined")
			}
		}
		_, _ = tr.DialContext(t.Context(), "tcp", "external.invalid:8100")
		if dials != 0 {
			t.Fatal("external dial")
		}
		for range 2 {
			_, _ = tr.DialContext(t.Context(), "tcp", c.authority)
		}
		if dials != 1 {
			t.Fatal("wrong dial count", dials)
		}
	}
}

// Each fake connection belongs to a single transport. No sockets or DNS.
type memory struct {
	c       cell
	conn    *net.TCPConn
	corrupt func(*http.Response, *httptrace.ClientTrace, *httptrace.GotConnInfo)
	closed  *atomic.Int32
}

func (m *memory) CloseIdleConnections() { m.closed.Add(1) }
func (m *memory) RoundTrip(r *http.Request) (*http.Response, error) {
	c := m.c
	if r.URL.String() != c.url || r.Host != c.authority || r.Header.Get("Accept-Encoding") != "identity" || r.Method != "GET" {
		return nil, errors.New("wrong request")
	}
	tr := httptrace.ContextClientTrace(r.Context())
	reused := m.conn != nil
	if !reused {
		m.conn = &net.TCPConn{}
		tr.ConnectStart("tcp4", c.target)
		time.Sleep(time.Microsecond)
		tr.ConnectDone("tcp4", c.target, nil)
	}
	info := httptrace.GotConnInfo{Reused: reused, Conn: m.conn}
	resp := &http.Response{
		StatusCode: 200, Proto: "HTTP/1.1", ProtoMajor: 1, ProtoMinor: 1, Header: http.Header{},
		Body: io.NopCloser(bytes.NewReader(c.payload)), ContentLength: int64(len(c.payload)),
	}
	if c.alpn != "" {
		resp.TLS = &tls.ConnectionState{
			HandshakeComplete: true, Version: tls.VersionTLS13, CipherSuite: tls.TLS_AES_128_GCM_SHA256,
			CurveID: tls.X25519MLKEM768, ServerName: c.host, NegotiatedProtocol: c.alpn,
			VerifiedChains: [][]*x509.Certificate{{{}}},
		}
		if !reused {
			tr.TLSHandshakeStart()
			time.Sleep(time.Microsecond)
			tr.TLSHandshakeDone(*resp.TLS, nil)
		}
	}
	if c.alpn == "h2" {
		resp.Proto = "HTTP/2.0"
		resp.ProtoMajor = 2
		resp.ProtoMinor = 0
	}
	if m.corrupt != nil {
		m.corrupt(resp, tr, &info)
	}
	tr.GotConn(info)
	tr.WroteRequest(httptrace.WroteRequestInfo{})
	return resp, nil
}

func TestBarrierAndSamples(t *testing.T) {
	for _, proto := range []string{"plain", "h1", "h2"} {
		for _, mode := range []string{"warm", "fresh"} {
			c := fixture(t, proto, mode, "small_json")
			var out bytes.Buffer
			var opened, closed atomic.Int32
			success := drive(t.Context(), c, strings.NewReader("go\n"), &out, func() connection {
				opened.Add(1)
				return &memory{c: c, closed: &closed}
			})
			var a ready
			var b end
			var report result
			dec := json.NewDecoder(&out)
			if !success || dec.Decode(&a) != nil || dec.Decode(&b) != nil || dec.Decode(&report) != nil || dec.Decode(&struct{}{}) != io.EOF {
				t.Fatal("bad receipt", proto, mode, out.String())
			}
			warm := mode == "warm"
			expectedPrime, expectedOpen := 0, 9
			if warm {
				expectedPrime, expectedOpen = 4, 4
			}
			if a.Event != "ready" || a.Primed != expectedPrime || a.Errors != 0 ||
				b.Event != "end" || b.Successes != 9 || b.Errors != 0 || b.ElapsedNS <= 0 ||
				report.Event != "result" || report.ElapsedNS != b.ElapsedNS || report.Successes != 9 ||
				len(report.Warmups) != expectedPrime || len(report.Samples) != 9 ||
				opened.Load() != int32(expectedOpen) || closed.Load() != opened.Load() {
				t.Fatalf("bad timing or counts %+v %+v %+v", a, b, report)
			}
			for i, s := range report.Samples {
				if s.Error != "" || s.LatencyNS < s.TTFBNS || s.TTFBNS <= 0 || s.Worker != i%4 ||
					s.Bytes != len(identity) || s.Reused != warm || (s.Dials == 0) != warm ||
					(s.Handshakes == 1) != (proto != "plain" && !warm) || s.ALPN != c.alpn ||
					s.Resumed || (s.Cipher == "TLS_AES_128_GCM_SHA256") != (proto != "plain") {
					t.Fatalf("bad row %+v", s)
				}
			}
		}
	}
}

func TestBadStartDoesNoMeasuredWork(t *testing.T) {
	for _, mode := range []string{"warm", "fresh"} {
		c := fixture(t, "plain", mode, "small_json")
		var out bytes.Buffer
		var closed, issued atomic.Int32
		ok := drive(t.Context(), c, strings.NewReader("no\n"), &out, func() connection {
			return &memory{c: c, closed: &closed, corrupt: func(_ *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) { issued.Add(1) }}
		})
		var a ready
		var b map[string]string
		dec := json.NewDecoder(&out)
		if ok || dec.Decode(&a) != nil || a.Event != "ready" || dec.Decode(&b) != nil || b["error"] != "start" ||
			int(issued.Load()) != a.Primed || closed.Load() != issued.Load() || dec.Decode(&struct{}{}) != io.EOF {
			t.Fatal("bad barrier or cleanup")
		}
	}
}

func TestRejectsChangedPredecessorAndLateCorruption(t *testing.T) {
	c := fixture(t, "h1", "warm", "file_download")
	var closed atomic.Int32
	m := &memory{c: c, closed: &closed}
	w := worker{cell: c, open: func() connection { return m }}
	defer w.close()
	if got := w.measure(t.Context(), false); got.Error != "" {
		t.Fatal(got)
	}
	m.corrupt = func(_ *http.Response, _ *httptrace.ClientTrace, info *httptrace.GotConnInfo) {
		info.Conn = &net.TCPConn{}
	}
	if got := w.measure(t.Context(), true); got.Error != "connection" {
		t.Fatal(got)
	}
	m.corrupt = func(resp *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) {
		payload := bytes.Clone(c.payload)
		payload[len(payload)-1] ^= 1
		resp.Body = io.NopCloser(bytes.NewReader(payload))
	}
	if got := w.measure(t.Context(), true); got.Error != "body" || got.Bytes != 1<<20 {
		t.Fatal(got)
	}
}

func TestFailedWriteIsAnOutcome(t *testing.T) {
	c := fixture(t, "plain", "warm", "small_json")
	tr := new(trace)
	hooks := tr.hooks()
	conn := &net.TCPConn{}
	hooks.GotConn(httptrace.GotConnInfo{Conn: conn, Reused: true})
	hooks.WroteRequest(httptrace.WroteRequestInfo{Err: io.ErrShortWrite})
	w := worker{cell: c, primed: conn}
	if w.checkTrace(tr, new(sample), true) {
		t.Fatal("counted a failed write")
	}
}

func TestAnyDeviationFails(t *testing.T) {
	for _, mutate := range []func(*http.Response, *httptrace.ClientTrace, *httptrace.GotConnInfo){
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) {
			r.Body = io.NopCloser(strings.NewReader(strings.ReplaceAll(identity, "0.3.6", "0.3.7")))
		},
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) {
			r.Body = io.NopCloser(strings.NewReader(identity + "!"))
		},
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) {
			r.Body = io.NopCloser(strings.NewReader(identity[:3]))
		},
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) { r.StatusCode = 302 },
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) { r.ProtoMajor = 1 },
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) { r.TLS.DidResume = true },
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) {
			r.TLS.Version = tls.VersionTLS12
		},
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) { r.TLS.CurveID = tls.X25519 },
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) {
			r.TLS.NegotiatedProtocol = "private-string"
		},
		func(r *http.Response, _ *httptrace.ClientTrace, _ *httptrace.GotConnInfo) { r.TLS.VerifiedChains = nil },
		func(_ *http.Response, tr *httptrace.ClientTrace, info *httptrace.GotConnInfo) { tr.GotConn(*info) },
		func(_ *http.Response, _ *httptrace.ClientTrace, info *httptrace.GotConnInfo) { info.Reused = true },
	} {
		for _, mode := range []string{"warm", "fresh"} {
			c := fixture(t, "h2", mode, "small_json")
			var out bytes.Buffer
			var closed atomic.Int32
			ok := drive(t.Context(), c, strings.NewReader("go\n"), &out, func() connection { return &memory{c: c, closed: &closed, corrupt: mutate} })
			if ok || strings.Contains(out.String(), "private-string") {
				t.Fatal("false pass or leakage")
			}
			var a ready
			var report result
			dec := json.NewDecoder(&out)
			if dec.Decode(&a) != nil {
				t.Fatal("missing ready")
			}
			if mode == "fresh" {
				var b end
				if dec.Decode(&b) != nil || b.Errors != 9 || b.Successes != 0 {
					t.Fatal("wrong failure counts")
				}
			} else if a.Errors != 4 {
				t.Fatal("missed prime errors")
			}
			if dec.Decode(&report) != nil || report.Event != "result" || len(report.Samples)+len(report.Warmups) != int(closed.Load()) {
				t.Fatal("lost rows or leaked transport")
			}
		}
	}
}
