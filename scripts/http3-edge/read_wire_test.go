package main

import (
	"context"
	"crypto/tls"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/quic-go/quic-go/http3"
)

const managedGet = "/api/app-engine/sessions/fixture/proxy/short"

func TestPrivateReadWire(t *testing.T) {
	var mu sync.Mutex
	const calls = 8
	origins := map[string]map[string]bool{}
	envelopes := map[string]bool{}
	ctx, addr, trust := policyEdge(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.TLS.CurveID != tls.X25519MLKEM768 || len(r.TLS.VerifiedChains) == 0 || r.TLS.DidResume || r.Method != "GET" {
			t.Error("hybrid-required private access changed")
		}
		mu.Lock()
		defer mu.Unlock()
		name := r.Header.Get("X-Test-Protocol")
		if origins[name] == nil {
			origins[name] = map[string]bool{}
		}
		origins[name][r.RemoteAddr] = true
		header := r.Header.Get(contextHeader)
		if header == "" || envelopes[header] {
			t.Error("missing per-request identity")
		}
		envelopes[header] = true
		fmt.Fprint(w, "request verified")
	}), 20*time.Second)

	for _, proto := range []string{"http/1.1", "h2", "h3"} {
		settings := trust.Clone()
		settings.NextProtos = []string{proto}
		var client http.RoundTripper
		if proto == "h3" {
			h3 := &http3.Transport{TLSClientConfig: settings}
			defer h3.Close()
			client = h3
		} else {
			protocols := new(http.Protocols)
			protocols.SetHTTP1(proto == "http/1.1")
			protocols.SetHTTP2(proto == "h2")
			transport := &http.Transport{Protocols: protocols, TLSClientConfig: settings}
			defer transport.CloseIdleConnections()
			client = transport
		}
		for range calls {
			r, err := http.NewRequestWithContext(ctx, "GET", "https://"+addr.String()+managedGet, nil)
			if err != nil {
				t.Fatal(err)
			}
			r.Header.Set("X-Test-Protocol", proto)
			res, err := client.RoundTrip(r)
			if err != nil {
				t.Fatal(err)
			}
			data, readErr := io.ReadAll(res.Body)
			if err := res.Body.Close(); err != nil || readErr != nil || res.StatusCode != 200 ||
				string(data) != "request verified" || res.TLS.NegotiatedProtocol != proto || res.TLS.CurveID != tls.X25519MLKEM768 {
				t.Fatalf("response mismatch on %s", proto)
			}
		}
		mu.Lock()
		count := len(origins[proto])
		mu.Unlock()
		want := calls
		if studyPrivateReads {
			want = 1
		}
		t.Logf("wire proto=%s sent=%d complete=%d sockets=%d study=%t", proto, calls, calls, count, studyPrivateReads)
		if count != want {
			t.Fatalf("%s private sockets = %d, want %d", proto, count, want)
		}
	}
	mu.Lock()
	defer mu.Unlock()
	if len(envelopes) != 3*calls {
		t.Fatal("dispatch count")
	}
}

func privateReadBridge(t *testing.T, handler http.Handler) (http.Handler, *readLeases) {
	t.Helper()
	cfg, target, _ := tlsFixtureWithHandler(t, tls.RequireAndVerifyClientCert, 200, handler, tls.X25519MLKEM768)
	cfg.TLSProfile = hybridRequired
	transport, err := newBackendTransports(cfg, target)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(transport.close)
	if (transport.reads != nil) != studyPrivateReads {
		t.Fatal("build setting mismatch")
	}
	idle := transport.pooled.MaxIdleConns
	if transport.reads != nil {
		idle += readIdleLimit
	}
	if idle != maxIdleBackendSockets || !transport.fresh.DisableKeepAlives || transport.pooled.MaxConnsPerHost != maxBackendSockets {
		t.Fatal("backend limits changed")
	}
	return newBridge(target, testGeneration, false, 0, transport), transport.reads
}

func readCall(ctx context.Context, edge http.Handler, method, path, authority, identity, session string) int {
	r := httptest.NewRequestWithContext(ctx, method, "https://"+authority+path, nil)
	r.Header.Set("Authorization", identity)
	r.Header.Set("Cookie", session)
	r.Header.Set("Idempotency-Key", "fixture")
	r.RemoteAddr = "127.0.0.1:55555"
	w := httptest.NewRecorder()
	edge.ServeHTTP(w, r)
	return w.Code
}

func TestPrivateReadLostResponseIsNotResent(t *testing.T) {
	var count atomic.Int64
	peers := make(chan string, 8)
	edge, _ := privateReadBridge(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		peers <- r.RemoteAddr
		if r.Header.Get("Idempotency-Key") != "fixture" {
			t.Error("missing application header")
		}
		if count.Add(1) == 2 {
			panic(http.ErrAbortHandler)
		}
		fmt.Fprint(w, "complete")
	}))
	ctx := readConnection(t.Context())
	for i, status := range []int{200, 502, 200} {
		got := readCall(ctx, edge, "GET", managedGet, "a.test", "fixture", "session=one")
		if got != status || count.Load() != int64(i+1) {
			t.Fatalf("result %d, dispatches %d", got, count.Load())
		}
	}
	a, b, c := <-peers, <-peers, <-peers
	if (a == b) != studyPrivateReads || b == c {
		t.Fatal("unexpected reuse after a lost response")
	}
}

func TestPrivateReadIsolationAndRevocation(t *testing.T) {
	sockets := make(chan string, 16)
	var revoked atomic.Bool
	edge, _ := privateReadBridge(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		sockets <- r.RemoteAddr
		if revoked.Load() {
			http.Error(w, "refused", http.StatusForbidden)
			return
		}
		fmt.Fprint(w, "ok")
	}))
	ctx := readConnection(t.Context())
	call := func(origin context.Context, path, host, user, session string, status int) string {
		t.Helper()
		if readCall(origin, edge, "GET", path, host, user, session) != status {
			t.Fatal("unexpected authorization outcome")
		}
		return <-sockets
	}
	const host, user, session = "one.test", "first", "session=one"
	first := call(ctx, managedGet, host, user, session, 200)
	for _, other := range []string{
		call(readConnection(t.Context()), managedGet, host, user, session, 200),
		call(ctx, managedGet, "two.test", user, session, 200),
		call(ctx, managedGet, host, "other", session, 200),
		call(ctx, managedGet, host, user, "session=two", 200),
		call(ctx, strings.Replace(managedGet, "fixture", "another", 1), host, user, session, 200),
		call(ctx, managedGet+"?v=1", host, user, session, 200),
	} {
		if other == first {
			t.Fatal("shared private socket outside scope")
		}
	}
	revoked.Store(true)
	refused := call(ctx, managedGet, host, user, session, 403)
	if (first == refused) != studyPrivateReads {
		t.Fatal("revocation did not exercise the expected socket")
	}
	revoked.Store(false)
	if call(ctx, managedGet, host, user, session, 200) == refused {
		t.Fatal("refused socket retained")
	}
	if readCall(ctx, edge, "POST", managedGet, host, user, session) != 200 {
		t.Fatal("write fixture")
	}
	post := <-sockets
	if call(ctx, managedGet, host, user, session, 200) == post {
		t.Fatal("reused write socket")
	}
}
