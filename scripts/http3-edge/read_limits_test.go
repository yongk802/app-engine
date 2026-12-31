package main

import (
	"context"
	"crypto/tls"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

type shortWriter struct {
	*httptest.ResponseRecorder
	fail error
}

func (w shortWriter) Write(b []byte) (int, error) {
	return len(b) - 1, w.fail
}

func TestPrivateReadDownstreamWriteFailure(t *testing.T) {
	edge, p := privateReadBridge(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Length", "8")
		_, _ = io.WriteString(w, "complete")
	}))
	for _, failure := range []error{nil, io.ErrClosedPipe} {
		ctx := readConnection(t.Context())
		r := httptest.NewRequestWithContext(ctx, "GET", "https://a.test"+managedGet, nil)
		r.RemoteAddr = "127.0.0.1:443"
		w := shortWriter{httptest.NewRecorder(), failure}
		func() {
			defer func() {
				if e := recover(); e != nil && e != http.ErrAbortHandler {
					panic(e)
				}
			}()
			edge.ServeHTTP(w, r)
		}()
		if w.Code != 200 || ctx.Err() != nil {
			t.Fatal("failed fixture before body copy")
		}
		if p != nil {
			counts := p.counts()
			if counts["idle"] != 0 || counts["active"] != 0 || counts["dials"] == 0 {
				t.Fatal(counts)
			}
		}
	}
}

func TestPrivateReadUsesSharedSocketAdmission(t *testing.T) {
	cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, 200, tls.X25519MLKEM768)
	cfg.TLSProfile = hybridRequired
	b, err := newBackendTransports(cfg, target)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(b.close)
	p := b.reads
	if p == nil {
		p = newReadLeases(b.pooled, target.Host)
	}
	t.Cleanup(p.close)
	if p.dial == b.pooled || p.dial.MaxConnsPerHost != 0 || b.pooled.MaxConnsPerHost != 128 ||
		b.fresh.MaxConnsPerHost != 128 || cap(b.sockets) != 128 {
		t.Fatal("incorrect socket accounting")
	}

	// Fill the shared semaphore in memory. No excess network traffic.
	for range cap(b.sockets) {
		b.sockets <- struct{}{}
	}
	for _, dial := range []*http.Transport{p.dial, b.fresh, b.pooled} {
		if c, e := dial.DialContext(t.Context(), "tcp", target.Host); c != nil || e == nil || e.Error() != "upstream connection capacity reached" {
			if c != nil {
				c.Close()
			}
			t.Fatal("bypassed shared cap")
		}
	}
	for range cap(b.sockets) {
		<-b.sockets
	}

	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	k := readScope{source: new(readSource)}
	base := testReadRequest(t, p, ctx)
	var wg sync.WaitGroup
	for _, leased := range []bool{true, false} {
		wg.Go(func() {
			for range 4 {
				r := base.Clone(ctx)
				var res *http.Response
				var err error
				if leased {
					res, err = p.send(r, k)
				} else {
					r.URL.Path = "/api/engine"
					res, err = b.RoundTrip(r)
				}
				if err != nil {
					t.Error(err)
					return
				}
				data, e := io.ReadAll(res.Body)
				if err = res.Body.Close(); e != nil || err != nil || string(data) != "verified bridge" {
					t.Error("response mismatch")
				}
			}
		})
	}
	wg.Wait()
	if counts := p.counts(); counts["dials"] != 1 || counts["hits"] != 3 || counts["active"] != 0 || len(b.sockets) != 2 {
		t.Fatal(counts)
	}
	p.close()
	b.close()
	if len(b.sockets) != 0 {
		t.Fatal("unreleased shared socket permits")
	}
	if _, err := p.borrow(ctx, k); !errors.Is(err, http.ErrServerClosed) {
		t.Fatal("post-shutdown admission")
	}
}
