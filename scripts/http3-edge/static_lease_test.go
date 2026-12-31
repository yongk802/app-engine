//go:build appengine_staticlease && !appengine_readreuse

package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"sync/atomic"
	"testing"
	"time"
)

type leaseCall struct{ peer, mode, id string }

func inspectLease(t *testing.T, r *http.Request) leaseCall {
	t.Helper()
	var env bridgeContext
	raw, err := base64.RawURLEncoding.DecodeString(r.Header.Get(contextHeader))
	if err != nil || json.Unmarshal(raw, &env) != nil || !isHex128(env.RequestID) || env.Generation != testGeneration ||
		env.Authority != r.Host || r.TLS.CurveID != tls.X25519MLKEM768 || len(r.TLS.VerifiedChains) == 0 ||
		r.TLS.DidResume || r.ProtoMajor != 1 {
		t.Error("invalid private identity")
	}
	return leaseCall{r.RemoteAddr, env.StaticRead, env.RequestID}
}

func leaseBridge(t *testing.T, handler http.HandlerFunc) (*bridgeHandler, *readLeases) {
	t.Helper()
	return leaseRouteBridge(t, handler, false)
}

func leaseRouteBridge(t *testing.T, handler http.HandlerFunc, includeEngine bool) (*bridgeHandler, *readLeases) {
	t.Helper()
	cfg, target, _ := tlsRouteFixture(t, tls.RequireAndVerifyClientCert, 200, handler, includeEngine, tls.X25519MLKEM768)
	cfg.StaticLab = true
	cfg.TLSProfile = hybridRequired
	b, err := newBackendTransports(cfg, target)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(b.close)
	if b.reads == nil || !b.reads.static || cap(b.sockets) != 128 ||
		b.pooled.MaxIdleConns+readIdleLimit != 32 || !b.fresh.DisableKeepAlives ||
		b.reads.dial == b.pooled || b.reads.dial.MaxConnsPerHost != 0 {
		t.Fatal("lease policy changed")
	}
	return buildProfileBridge(target, testGeneration, false, 9031, b, "", nil, true), b.reads
}

func leaseBody(w http.ResponseWriter, proof string) {
	w.Header().Set("Content-Length", "65536")
	w.Header().Set("Content-Type", "application/json")
	if proof != "" {
		w.Header().Set(staticHeader, proof)
	}
	_, _ = w.Write(bytes.Repeat([]byte{'x'}, 65536))
}

func sendStatic(t *testing.T, h http.Handler, r *http.Request, code int) {
	t.Helper()
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != code || (code == 200 && (!bytes.Equal(w.Body.Bytes(), bytes.Repeat([]byte{'x'}, 65536)))) ||
		w.Header().Get(staticHeader) != "" {
		t.Fatalf("response %d bytes %d", w.Code, w.Body.Len())
	}
}

func TestStaticLeaseBindingAndInvalidation(t *testing.T) {
	peers := make(chan leaseCall, 16)
	bridge, p := leaseBridge(t, func(w http.ResponseWriter, r *http.Request) {
		c := inspectLease(t, r)
		peers <- c
		leaseBody(w, c.id)
	})
	server := &http.Server{ConnContext: func(ctx context.Context, _ net.Conn) context.Context { return readConnection(ctx) }}
	p.watchTCP(server)
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	one, two := server.ConnContext(t.Context(), a), server.ConnContext(t.Context(), b)
	ids := map[string]bool{}
	seen := map[string]bool{}
	prev := ""
	for _, tc := range []struct {
		ctx                context.Context
		path, header, mode string
	}{
		{one, staticTestPath, "", "probe"}, {one, staticTestPath, "", "lease"},
		{two, staticTestPath, "", "probe"}, {two, staticTestPath, "", "lease"},
		{one, "/apps/demo/other.json", "", "probe"}, {one, staticTestPath, "", "probe"},
		{one, staticTestPath, "Authorization", ""}, {one, staticTestPath, "", "probe"},
		{one, staticTestPath, "Cookie", ""}, {one, staticTestPath, "", "probe"},
		{one, staticTestPath, "Range", ""}, {one, staticTestPath, "", "probe"},
	} {
		r := staticExample().WithContext(tc.ctx)
		r.RequestURI, r.URL.Path = tc.path, tc.path
		if tc.header != "" {
			r.Header.Set(tc.header, "fixture")
		}
		sendStatic(t, bridge, r, 200)
		c := <-peers
		if c.mode != tc.mode || ids[c.id] || (tc.mode == "lease" && c.peer != prev) ||
			(tc.mode != "lease" && seen[c.peer]) {
			t.Fatalf("bad scope on %s / %s", tc.path, tc.header)
		}
		prev = c.peer
		ids[c.id], seen[c.peer] = true, true
	}
	if p.counts()["idle"] != 2 || p.counts()["hits"] != 2 {
		t.Fatal(p.counts())
	}
	server.ConnState(a, http.StateClosed)
	server.ConnState(b, http.StateClosed)
	if p.counts()["idle"] != 0 || p.counts()["active"] != 0 {
		t.Fatal("closed front retained an idle lease")
	}
	sendStatic(t, bridge, staticExample().WithContext(one), 502)
	if len(peers) != 0 {
		t.Fatal("dispatch after frontend close")
	}
}

func TestStaticLeaseNoReplayAndNoMissingProof(t *testing.T) {
	for _, failure := range []string{"lost", "missing", "denied", "rebound", "changed", "cookie"} {
		t.Run(failure, func(t *testing.T) {
			var dispatched atomic.Int32
			peers := make(chan leaseCall, 6)
			bridge, p := leaseBridge(t, func(w http.ResponseWriter, r *http.Request) {
				c := inspectLease(t, r)
				peers <- c
				if dispatched.Add(1) == 2 {
					switch failure {
					case "lost":
						panic(http.ErrAbortHandler)
					case "missing":
						c.id = ""
					case "changed":
						c.id = requestID()
					case "cookie":
						w.Header().Set("Set-Cookie", "fixture=x")
					case "denied":
						w.WriteHeader(403)
						return
					case "rebound":
						w.WriteHeader(412)
						return
					}
				}
				leaseBody(w, c.id)
			})
			ctx := readConnection(t.Context())
			code := 502
			if failure == "denied" {
				code = 403
			}
			if failure == "rebound" {
				code = 412
			}
			for i, want := range []int{200, code, 200} {
				sendStatic(t, bridge, staticExample().WithContext(ctx), want)
				if int(dispatched.Load()) != i+1 || p.counts()["active"] != 0 || (i == 1 && p.counts()["idle"] != 0) {
					t.Fatal("duplicate dispatch or lease leak", p.counts())
				}
			}
			a, b, c := <-peers, <-peers, <-peers
			if a.peer != b.peer || b.peer == c.peer || b.mode != "lease" || c.mode != "probe" {
				t.Fatal("incorrect retirement")
			}
		})
	}
}

type leaseFailWriter struct {
	*httptest.ResponseRecorder
	flushFailure bool
	sent         int
}

func (w *leaseFailWriter) Write(p []byte) (int, error) {
	w.sent += len(p)
	if !w.flushFailure && w.sent >= 65536 {
		return len(p) - 1, nil
	}
	return w.ResponseRecorder.Write(p)
}
func (w *leaseFailWriter) FlushError() error {
	if w.flushFailure {
		return io.ErrClosedPipe
	}
	return nil
}

func TestStaticLeaseDownstreamFailure(t *testing.T) {
	bridge, p := leaseBridge(t, func(w http.ResponseWriter, r *http.Request) { leaseBody(w, inspectLease(t, r).id) })
	for _, flush := range []bool{true, false} {
		ctx := readConnection(t.Context())
		sendStatic(t, bridge, staticExample().WithContext(ctx), 200)
		w := &leaseFailWriter{ResponseRecorder: httptest.NewRecorder(), flushFailure: flush}
		bridge.ServeHTTP(w, staticExample().WithContext(ctx))
		if w.sent != 65536 || p.counts()["idle"] != 0 || p.counts()["active"] != 0 {
			t.Fatal("failed frontend returned socket")
		}
	}
}

func TestStaticLeaseCanceledWhileReading(t *testing.T) {
	var calls atomic.Int32
	started, stopped := make(chan struct{}), make(chan struct{})
	bridge, p := leaseBridge(t, func(w http.ResponseWriter, r *http.Request) {
		c := inspectLease(t, r)
		if calls.Add(1) == 1 {
			leaseBody(w, c.id)
			return
		}
		if c.mode != "lease" {
			t.Error("expected an active lease")
		}
		w.Header().Set(staticHeader, c.id)
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Content-Length", "65536")
		_, _ = w.Write(make([]byte, 8192))
		w.(http.Flusher).Flush()
		close(started)
		select {
		case <-r.Context().Done():
			close(stopped)
		case <-time.After(5 * time.Second):
			t.Error("private cancellation missing")
		}
	})
	ctx, cancel := context.WithCancel(readConnection(t.Context()))
	defer cancel()
	sendStatic(t, bridge, staticExample().WithContext(ctx), 200)
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		bridge.ServeHTTP(httptest.NewRecorder(), staticExample().WithContext(ctx))
	}()
	select {
	case <-started:
		cancel()
	case <-time.After(3 * time.Second):
		t.Fatal("body not started")
	}
	for _, ch := range []chan struct{}{stopped, finished} {
		select {
		case <-ch:
		case <-time.After(3 * time.Second):
			t.Fatal("cancel did not complete")
		}
	}
	if calls.Load() != 2 || p.counts()["idle"] != 0 || p.counts()["active"] != 0 {
		t.Fatal("interrupted socket retained")
	}
}

func TestStaticLeaseKnownStaleBeforeDispatch(t *testing.T) {
	var calls atomic.Int32
	bridge, p := leaseBridge(t, func(w http.ResponseWriter, r *http.Request) {
		c := inspectLease(t, r)
		if c.mode != "probe" {
			t.Error("used a retired lease")
		}
		calls.Add(1)
		leaseBody(w, c.id)
	})
	ctx := readConnection(t.Context())
	sendStatic(t, bridge, staticExample().WithContext(ctx), 200)
	p.mu.Lock()
	item := p.idle[ctx.Value(sourceKey{}).(*readSource)]
	p.mu.Unlock()
	if item == nil {
		t.Fatal("nothing parked")
	}
	if err := item.conn.Close(); err != nil {
		t.Fatal(err)
	}
	sendStatic(t, bridge, staticExample().WithContext(ctx), 200)
	if calls.Load() != 2 || p.counts()["dials"] != 2 || p.counts()["hits"] != 0 {
		t.Fatal("stale path retried")
	}
}

func TestStaticLeaseFrontRetirementDuringCopy(t *testing.T) {
	var calls atomic.Int32
	held, proceed := make(chan struct{}), make(chan struct{})
	bridge, p := leaseBridge(t, func(w http.ResponseWriter, r *http.Request) {
		c := inspectLease(t, r)
		if calls.Add(1) == 2 {
			close(held)
			select {
			case <-proceed:
			case <-time.After(4 * time.Second):
				t.Error("did not retire")
			}
		}
		leaseBody(w, c.id)
	})
	ctx := readConnection(t.Context())
	sendStatic(t, bridge, staticExample().WithContext(ctx), 200)
	done := make(chan struct{})
	go func() { defer close(done); bridge.ServeHTTP(httptest.NewRecorder(), staticExample().WithContext(ctx)) }()
	select {
	case <-held:
	case <-time.After(2 * time.Second):
		t.Fatal("no request")
	}
	p.retire(ctx.Value(sourceKey{}).(*readSource), true)
	close(proceed)
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("did not complete")
	}
	if p.counts()["idle"] != 0 || p.counts()["active"] != 0 {
		t.Fatal("idle socket returned after close")
	}
}

// File replacement may change eligibility without changing authorization.
// Deliver the response once and retire a now-ineligible private socket.
func TestStaticLeaseFileSizeChange(t *testing.T) {
	for _, size := range []int{0, 32768} {
		t.Run(strconv.Itoa(size), func(t *testing.T) {
			var calls atomic.Int32
			modes := make(chan string, 6)
			want := bytes.Repeat([]byte{'y'}, size)
			bridge, p := leaseBridge(t, func(w http.ResponseWriter, r *http.Request) {
				c := inspectLease(t, r)
				modes <- c.mode
				if calls.Add(1) != 2 {
					leaseBody(w, c.id)
					return
				}
				w.Header().Set(staticHeader, c.id)
				w.Header().Set("Content-Length", strconv.Itoa(size))
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(200)
				_, _ = w.Write(want)
			})
			ctx := readConnection(t.Context())
			sendStatic(t, bridge, staticExample().WithContext(ctx), 200)
			w := httptest.NewRecorder()
			bridge.ServeHTTP(w, staticExample().WithContext(ctx))
			if w.Code != 200 || !bytes.Equal(w.Body.Bytes(), want) || w.Header().Get(staticHeader) != "" ||
				p.counts()["idle"] != 0 || calls.Load() != 2 {
				t.Fatalf("resized file %d, status %d", size, w.Code)
			}
			sendStatic(t, bridge, staticExample().WithContext(ctx), 200)
			if calls.Load() != 3 || <-modes != "probe" || <-modes != "lease" || <-modes != "probe" {
				t.Fatal("incorrect reuse after resize")
			}
		})
	}
}
