//go:build appengine_h3identity && appengine_staticlease && !appengine_readreuse

package main

import (
	"context"
	"crypto/tls"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func identityExample(ctx context.Context) *http.Request {
	r := httptest.NewRequestWithContext(ctx, "GET", "/api/engine", nil)
	r.RemoteAddr = "127.0.0.1:1234"
	r.Host = "localhost:9031"
	r.TLS = &tls.ConnectionState{HandshakeComplete: true, Version: tls.VersionTLS13, CurveID: tls.X25519MLKEM768,
		ServerName: "localhost", NegotiatedProtocol: "h3"}
	r.Header.Set("Accept-Encoding", "identity")
	r.ProtoMajor, r.ProtoMinor, r.ContentLength = 3, 0, -1
	r.Body = io.NopCloser(strings.NewReader(""))
	return r
}

func TestIdentityLeaseExactH3Only(t *testing.T) {
	peers := make(chan leaseCall, 48)
	bridge, p := leaseRouteBridge(t, func(w http.ResponseWriter, r *http.Request) {
		c := inspectLease(t, r)
		if c.mode != "" {
			t.Error("unexpected static authorization")
		}
		peers <- c
		body, err := io.ReadAll(r.Body)
		if err != nil || len(body) != 0 && string(body) != "the complete body" {
			t.Error("changed request")
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Content-Length", "2")
		_, _ = io.WriteString(w, "{}")
	}, true)
	one, other := readConnection(t.Context()), readConnection(t.Context())
	request := func(ctx context.Context, change func(*http.Request)) leaseCall {
		t.Helper()
		r := identityExample(ctx)
		if change != nil {
			change(r)
		}
		w := httptest.NewRecorder()
		bridge.ServeHTTP(w, r)
		if w.Code != 200 || w.Body.String() != "{}" || len(peers) != 1 {
			t.Fatalf("unexpected status %d or dispatch count %d", w.Code, len(peers))
		}
		return <-peers
	}
	a, b, c := request(one, nil), request(one, nil), request(other, nil)
	if a.peer != b.peer || b.peer == c.peer || a.id == b.id || a.id == c.id || b.id == c.id {
		t.Fatal("wrong connection or request identity")
	}
	for _, change := range []func(*http.Request){
		func(r *http.Request) { r.Header.Set("Cookie", "dummy") },
		func(r *http.Request) { r.Header.Set("Authorization", "dummy") },
		func(r *http.Request) { r.Header.Set("Idempotency-Key", "dummy") },
		func(r *http.Request) { r.Header.Set("X-Forwarded-For", "fixture") },
		func(r *http.Request) { r.URL.RawQuery = "other" },
		func(r *http.Request) { r.URL.ForceQuery = true },
		func(r *http.Request) { r.URL.RawPath = "/api/%65ngine" },
		func(r *http.Request) { r.RequestURI = "/api/engine?" },
		func(r *http.Request) { r.Host = "other.localhost:9031" },
		func(r *http.Request) { r.Host = "localhost:9032" },
		func(r *http.Request) { r.TLS.ServerName = "other.localhost" },
		func(r *http.Request) { r.TLS.CurveID = tls.X25519 },
		func(r *http.Request) { r.TLS.DidResume = true },
		func(r *http.Request) { r.Header.Add("Accept-Encoding", "identity") },
		func(r *http.Request) { r.Body = io.NopCloser(strings.NewReader("the complete body")) },
		func(r *http.Request) {
			r.Body = io.NopCloser(resourceReader(func([]byte) (int, error) {
				r.Trailer = http.Header{"Late": {"no"}}
				return 0, io.EOF
			}))
		},
	} {
		before := p.counts()
		old := request(one, nil)
		denied := request(one, change)
		next := request(one, nil)
		if old.peer == denied.peer || old.peer == next.peer || next.peer == denied.peer ||
			p.counts()["identity_dials"] != before["identity_dials"]+1 ||
			p.counts()["identity_hits"] != before["identity_hits"]+1 {
			t.Fatalf("unexpected lease on changed request: %v -> %v", before, p.counts())
		}
	}
	if p.counts()["idle"] != 2 || p.counts()["active"] != 0 {
		t.Fatal(p.counts())
	}
}

func TestIdentityLeaseOneAttemptAndRetirement(t *testing.T) {
	for _, failure := range []string{"lost", "denied", "cookie", "media", "badwrite"} {
		t.Run(failure, func(t *testing.T) {
			peers := make(chan leaseCall, 5)
			bridge, p := leaseRouteBridge(t, func(w http.ResponseWriter, r *http.Request) {
				peers <- inspectLease(t, r)
				w.Header().Set("Content-Type", "application/json")
				if len(peers) == 2 {
					switch failure {
					case "lost":
						panic(http.ErrAbortHandler)
					case "denied":
						w.WriteHeader(403)
						return
					case "cookie":
						w.Header().Set("Set-Cookie", "fixture=x")
					case "media":
						w.Header().Set("Content-Type", "text/plain")
					}
				}
				w.Header().Set("Content-Length", "2")
				_, _ = io.WriteString(w, "{}")
			}, true)
			ctx := readConnection(t.Context())
			for i := 0; i < 2; i++ {
				w := httptest.NewRecorder()
				var writer http.ResponseWriter = w
				if i == 1 && failure == "badwrite" {
					writer = identityFailedWriter{w}
				}
				bridge.ServeHTTP(writer, identityExample(ctx))
				if i == 1 && (failure == "lost" && w.Code != 502 || failure == "denied" && w.Code != 403) {
					t.Fatal("unexpected failure response")
				}
			}
			if len(peers) != 2 || p.counts()["idle"] != 0 || p.counts()["active"] != 0 ||
				p.counts()["identity_hits"] != 1 || (<-peers).peer != (<-peers).peer {
				t.Fatal(p.counts())
			}
		})
	}
}

type identityFailedWriter struct{ *httptest.ResponseRecorder }

func (w identityFailedWriter) Write([]byte) (int, error) { return 0, io.ErrClosedPipe }

func TestIdentityLeasePendingRequestUsesFreshConnection(t *testing.T) {
	var calls atomic.Int32
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		c := inspectLease(t, r)
		if c.mode != "" || !r.Close {
			t.Error("non-fresh dispatch")
		}
		if _, err := io.Copy(io.Discard, r.Body); err != nil {
			t.Error(err)
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Content-Length", "2")
		_, _ = io.WriteString(w, "{}")
	})
	cfg, target, _ := tlsRouteFixture(t, tls.RequireAndVerifyClientCert, 200, handler, true, tls.X25519MLKEM768)
	cfg.StaticLab, cfg.TLSProfile = true, hybridRequired
	b, err := newBackendTransports(cfg, target)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(b.close)
	release := make(chan struct{})
	wrapped := resourceRoundTripper(func(out *http.Request) (*http.Response, error) {
		close(release)
		return b.RoundTrip(out)
	})
	bridge := buildProfileBridge(target, testGeneration, false, 9031, wrapped, "", nil, true)
	r := identityExample(readConnection(t.Context()))
	r.Body = io.NopCloser(resourceReader(func([]byte) (int, error) {
		select {
		case <-release:
			return 0, io.EOF
		case <-time.After(2 * time.Second):
			return 0, io.ErrNoProgress
		}
	}))
	w := httptest.NewRecorder()
	bridge.ServeHTTP(w, r)
	got := b.reads.counts()
	if w.Code != 200 || w.Body.String() != "{}" || calls.Load() != 1 || got["dials"]+got["hits"] != 0 ||
		got["late_empty_fresh"] != 0 || got["late_identity_fresh"] != 1 {
		t.Fatal(got)
	}
}

func TestIdentityLeaseRequiresAnonymousExactH3AndLiveSource(t *testing.T) {
	for _, change := range []func(*http.Request){
		func(r *http.Request) { r.Method = "POST" },
		func(r *http.Request) { r.Method = "HEAD" },
		func(r *http.Request) { r.Close = true },
		func(r *http.Request) { r.ContentLength = 0 },
		func(r *http.Request) { r.ProtoMajor = 2 },
		func(r *http.Request) { r.ProtoMinor = 1 },
		func(r *http.Request) { r.Host = "localhost" },
		func(r *http.Request) { r.URL.Path = "/api/mcp" },
		func(r *http.Request) { r.Trailer = http.Header{"X-Test": nil} },
		func(r *http.Request) { r.TransferEncoding = []string{"chunked"} },
		func(r *http.Request) { r.TLS = nil },
		func(r *http.Request) { r.TLS.HandshakeComplete = false },
		func(r *http.Request) { r.TLS.NegotiatedProtocol = "h2" },
		func(r *http.Request) { r.Header.Add("Range", "bytes=0-4") },
		func(r *http.Request) {
			r.Body = io.NopCloser(resourceReader(func([]byte) (int, error) { return 0, context.Canceled }))
		},
	} {
		r := identityExample(readConnection(t.Context()))
		change(r)
		_, r = watchStaticWrites(httptest.NewRecorder(), keepOriginalTrailers(r))
		p := staticPair(r)
		scopeIdentity(p, 9031)
		if p.Out.Context().Value(readKey{}) != nil {
			t.Fatal("noncanonical read received a lease")
		}
	}
}
