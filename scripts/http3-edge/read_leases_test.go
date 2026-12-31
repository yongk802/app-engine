package main

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestPrivateReadEligibleOnlyAfterEmptyBody(t *testing.T) {
	makeProxy := func() *httputil.ProxyRequest {
		r := httptest.NewRequestWithContext(readConnection(t.Context()), "GET", "https://server.test"+managedGet, nil)
		r.ProtoMajor = 3
		r.ContentLength = -1
		r = keepOriginalTrailers(r)
		return &httputil.ProxyRequest{In: r, Out: r.Clone(r.Context())}
	}
	hasRead := func(p *httputil.ProxyRequest) bool {
		scopeRead(p)
		return p.Out.Context().Value(readKey{}) != nil
	}
	if !hasRead(makeProxy()) {
		t.Fatal("empty H3 GET excluded")
	}
	for _, change := range []func(*http.Request){
		func(r *http.Request) { r.Close = true },
		func(r *http.Request) { r.ContentLength = 1 },
		func(r *http.Request) { r.Method = http.MethodPost },
		func(r *http.Request) { r.ProtoMajor = 2 },
		func(r *http.Request) { r.URL.RawPath = "/alias" },
		func(r *http.Request) { r.URL.Path = "/mcp" },
		func(r *http.Request) { r.URL.Path = "/apps/example/entry-point" },
		func(r *http.Request) { r.URL.ForceQuery = true },
		func(r *http.Request) { r.Header.Add("Cookie", "a"); r.Header.Add("Cookie", "b") },
		func(r *http.Request) { r.Header.Add("Authorization", "a"); r.Header.Add("Authorization", "b") },
		func(r *http.Request) { r.Header.Add("Expect", "100-continue") },
		func(r *http.Request) { r.TransferEncoding = []string{"chunked"} },
		func(r *http.Request) { r.Trailer = http.Header{"Marker": nil} },
	} {
		p := makeProxy()
		change(p.In)
		if hasRead(p) {
			t.Fatal("unexpected scope")
		}
	}
	for _, pending := range []bool{false, true} {
		p := makeProxy()
		const input = "whole original body"
		p.Out.Body = io.NopCloser(strings.NewReader(input))
		var writer *io.PipeWriter
		if pending {
			p.Out.Body, writer = io.Pipe()
		}
		if hasRead(p) {
			t.Fatal("body on reused connection")
		}
		if pending {
			go func() { defer writer.Close(); _, _ = io.WriteString(writer, input) }()
		}
		raw, err := io.ReadAll(p.Out.Body)
		if err != nil || string(raw) != input {
			t.Fatal("first byte lost")
		}
		p.Out.Body.Close()
	}
	raw, writer := io.Pipe()
	p := makeProxy()
	p.Out.Body = raw
	if hasRead(p) {
		t.Fatal("blocked body reused")
	}
	if err := p.Out.Body.Close(); err != nil {
		t.Fatal(err)
	}
	select {
	case <-p.Out.Body.(*firstRead).done:
	case <-time.After(time.Second):
		t.Fatal("reader leaked")
	}
	writer.Close()
}

func TestPrivateReadRejectsLateTrailers(t *testing.T) {
	for _, diagnostics := range []bool{false, true} {
		ctx := readConnection(t.Context())
		if diagnostics {
			ctx = newEdgeDiagnostics().connection(ctx)
		}
		r := httptest.NewRequestWithContext(ctx, "GET", "https://server.test"+managedGet, nil)
		r.ProtoMajor = 3
		r.ContentLength = -1
		trailerSet := make(chan struct{})
		r.Body = io.NopCloser(resourceReader(func([]byte) (int, error) {
			r.Trailer = http.Header{"Final-Marker": []string{"yes"}}
			close(trailerSet)
			return 0, io.EOF
		}))
		in, _ := beginObservation(keepOriginalTrailers(r))
		p := &httputil.ProxyRequest{In: in, Out: in.Clone(in.Context())}
		scopeRead(p)
		select {
		case <-trailerSet:
		case <-time.After(time.Second):
			t.Fatal("trailer read did not finish")
		}
		if p.Out.Context().Value(readKey{}) != nil || r.Trailer.Get("Final-Marker") != "yes" {
			t.Fatal("late trailer eligible")
		}
	}
}

func newPrivateFixture(t *testing.T) *readLeases {
	t.Helper()
	cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, 200, tls.X25519MLKEM768)
	cfg.TLSProfile = hybridRequired
	b, err := newBackendTransports(cfg, target)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(b.close)
	p := newReadLeases(b.pooled, target.Host)
	t.Cleanup(p.close)
	return p
}

func testReadRequest(t *testing.T, p *readLeases, ctx context.Context) *http.Request {
	t.Helper()
	req, err := http.NewRequestWithContext(ctx, "GET", "https://"+p.target+managedGet, nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set(contextHeader, "fixture")
	return req
}

func TestPrivateReadIdleLimitsAndShutdown(t *testing.T) {
	p := newPrivateFixture(t)
	req := testReadRequest(t, p, t.Context())
	scopes := make([]readScope, readIdleLimit+1)
	for i := range scopes {
		scopes[i].source = new(readSource)
		res, err := p.send(req.Clone(t.Context()), scopes[i])
		if err != nil {
			t.Fatal(err)
		}
		if _, err := io.Copy(io.Discard, res.Body); err != nil {
			t.Fatal(err)
		}
		if err := res.Body.Close(); err != nil {
			t.Fatal(err)
		}
	}
	counts := p.counts()
	if counts["peak_idle"] != readIdleLimit || counts["idle"] > readIdleLimit || counts["active"] != 0 || counts["dials"] != len(scopes) {
		t.Fatal(counts)
	}
	s := scopes[0]
	c, err := p.borrow(t.Context(), s)
	if err != nil {
		t.Fatal(err)
	}
	if p.counts()["hits"] != 1 {
		t.Fatal("expected reuse")
	}
	p.close()
	p.release(c, true)
	if c.conn.Err() == nil || p.counts()["idle"] != 0 || p.counts()["active"] != 0 {
		t.Fatal("shutdown leak")
	}
	if _, err := p.borrow(t.Context(), s); !errors.Is(err, http.ErrServerClosed) {
		t.Fatal("admitted after close")
	}
}

func TestPrivateReadReturnedSocketExpires(t *testing.T) {
	p := newPrivateFixture(t)
	s := readScope{source: new(readSource)}
	c, err := p.borrow(t.Context(), s)
	if err != nil {
		t.Fatal(err)
	}
	c.expires = time.Now().Add(10 * time.Millisecond)
	p.release(c, true)
	deadline := time.Now().Add(time.Second)
	for c.conn.Err() == nil && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if c.conn.Err() == nil || p.counts()["idle"] != 0 {
		t.Fatal("expiry leak")
	}
	c, err = p.borrow(t.Context(), s)
	if err != nil {
		t.Fatal(err)
	}
	c.expires = time.Now().Add(-time.Second)
	p.release(c, true)
	if c.conn.Err() == nil {
		t.Fatal("expired lease retained")
	}
}

func TestPrivateReadExclusiveAndPartial(t *testing.T) {
	p := newPrivateFixture(t)
	k := readScope{source: new(readSource)}
	r := testReadRequest(t, p, t.Context())
	var wg sync.WaitGroup
	const n = 6
	for range n {
		wg.Go(func() {
			res, err := p.send(r.Clone(t.Context()), k)
			if err != nil {
				t.Error(err)
				return
			}
			buf, err := io.ReadAll(res.Body)
			if err != nil || string(buf) != "verified bridge" {
				t.Error("delivery")
			}
			if err := res.Body.Close(); err != nil {
				t.Error(err)
			}
		})
	}
	wg.Wait()
	if counts := p.counts(); counts["peak_idle"] != 1 || counts["active"] != 0 {
		t.Fatal(counts)
	}
	res, err := p.send(r, k)
	if err != nil {
		t.Fatal(err)
	}
	if err := res.Body.Close(); err != nil {
		t.Fatal(err)
	}
	if p.counts()["idle"] != 0 {
		t.Fatal("incomplete response reused")
	}
	r.URL.Host = "unmatched.invalid"
	if _, err := p.send(r, k); err == nil {
		t.Fatal("unexpected private target")
	}
}

func TestPrivateReadCancellation(t *testing.T) {
	started, stopped := make(chan struct{}), make(chan struct{})
	edge, p := privateReadBridge(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		close(started)
		select {
		case <-r.Context().Done():
			close(stopped)
		case <-time.After(4 * time.Second):
			t.Error("upstream context remained active")
		}
	}))
	ctx, cancel := context.WithCancel(readConnection(t.Context()))
	defer cancel()
	done := make(chan int, 1)
	go func() { done <- readCall(ctx, edge, "GET", managedGet, "a.test", "fixture", "session=one") }()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		t.Fatal("no request")
	}
	cancel()
	select {
	case <-stopped:
	case <-time.After(3 * time.Second):
		t.Fatal("upstream cancellation")
	}
	select {
	case status := <-done:
		if status != 502 {
			t.Error(fmt.Sprintf("cancelled request status %d", status))
		}
	case <-time.After(time.Second):
		t.Fatal("unreclaimed request")
	}
	if p != nil && (p.counts()["idle"] != 0 || p.counts()["active"] != 0) {
		t.Fatal("cancelled socket retained")
	}
}
