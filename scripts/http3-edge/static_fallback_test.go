//go:build appengine_staticlease && !appengine_readreuse

package main

import (
	"crypto/tls"
	"io"
	"net/http"
	"sync/atomic"
	"testing"
	"time"
)

func TestStaticLeaseDelayedFINAccounting(t *testing.T) {
	for _, which := range []string{"empty", "data", "trailer", "denied"} {
		t.Run(which, func(t *testing.T) {
			var calls atomic.Int32
			handler := func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				c := inspectLease(t, r)
				payload, err := io.ReadAll(r.Body)
				if err != nil || c.mode != "" || !r.Close || (which == "data") != (string(payload) == "x") {
					t.Error("expected one ordinary fresh request with its original body")
				}
				if which == "denied" {
					w.WriteHeader(403)
					return
				}
				leaseBody(w, "")
			}
			cfg, target, _ := tlsFixtureWithHandler(t, tls.RequireAndVerifyClientCert, 200, http.HandlerFunc(handler), tls.X25519MLKEM768)
			cfg.StaticLab, cfg.TLSProfile = true, hybridRequired
			b, err := newBackendTransports(cfg, target)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(b.close)
			// Hold the first read until the bridge dispatches the ordinary
			// request. No scheduling or sleep assumptions for the timeout.
			release := make(chan struct{})
			wrapped := resourceRoundTripper(func(out *http.Request) (*http.Response, error) {
				close(release)
				return b.RoundTrip(out)
			})
			bridge := buildProfileBridge(target, testGeneration, false, 9031, wrapped, "", nil, true)
			r := staticExample().WithContext(readConnection(t.Context()))
			r.ProtoMajor, r.ProtoMinor, r.TLS.NegotiatedProtocol = 3, 0, "h3"
			r.ContentLength = -1
			r.Body = io.NopCloser(resourceReader(func(p []byte) (int, error) {
				select {
				case <-release:
				case <-time.After(2 * time.Second):
					return 0, io.ErrNoProgress
				}
				switch which {
				case "data":
					return copy(p, "x"), io.EOF
				case "trailer":
					r.Trailer = http.Header{"Late": {"yes"}}
				}
				return 0, io.EOF
			}))
			status, counted := 200, 0
			switch which {
			case "denied":
				status = 403
			case "empty":
				counted = 1
			}
			sendStatic(t, bridge, r, status)
			got := b.reads.counts()
			if calls.Load() != 1 || got["dials"]+got["hits"] != 0 || got["late_empty_fresh"] != counted {
				t.Fatalf("unexpected routing, dispatches %d private counts %v", calls.Load(), got)
			}
		})
	}
}
