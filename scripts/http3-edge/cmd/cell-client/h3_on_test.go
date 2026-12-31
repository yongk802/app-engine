//go:build appengine_cellh3

package main

import (
	"bytes"
	"crypto/tls"
	"net"
	"net/http"
	"strconv"
	"sync/atomic"
	"testing"
	"time"

	"github.com/quic-go/quic-go/http3"
)

func TestLoopbackHTTP3Cell(t *testing.T) {
	cert, roots := memoryTLS(t)
	for _, test := range []struct {
		mode string
		bad  bool
	}{{"warm", false}, {"fresh", false}, {"warm", true}} {
		conn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
		if err != nil {
			t.Fatal(err)
		}
		port := conn.LocalAddr().(*net.UDPAddr).Port
		c, ok := parse([]string{"--protocol", "h3", "--port", strconv.Itoa(port), "--ca", "lab",
			"--mode", test.mode, "--workers", "1", "--requests", "3", "--workload", "file_download"})
		if !ok {
			t.Fatal("parse")
		}
		payload := bytes.Clone(c.payload)
		if test.bad {
			payload[len(payload)-1] ^= 1
		}
		var calls atomic.Int32
		server := &http3.Server{TLSConfig: &tls.Config{Certificates: []tls.Certificate{cert},
			CurvePreferences: []tls.CurveID{tls.X25519MLKEM768}, SessionTicketsDisabled: true},
			Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if r.Method != "GET" || r.Host != c.authority || r.TLS.NegotiatedProtocol != "h3" ||
					r.TLS.CurveID != tls.X25519MLKEM768 || r.TLS.DidResume || r.ProtoMajor != 3 {
					t.Error("wire")
				}
				w.Header().Set("Content-Length", strconv.Itoa(len(payload)))
				_, _ = w.Write(payload)
			})}
		done := make(chan struct{})
		go func() { defer close(done); _ = server.Serve(conn) }()
		func() {
			defer conn.Close()
			defer server.Close()
			w := worker{cell: c, open: func() connection { return openH3(c, roots) }}
			defer w.close()
			for i := range 3 {
				s := w.measure(t.Context(), test.mode == "warm" && i > 0)
				if test.bad {
					if s.Error != "body" {
						t.Fatalf("corruption result %s", s.Error)
					}
					return
				}
				if s.Error != "" || s.HTTP != "HTTP/3.0" || s.ALPN != "h3" || s.TTFBNS <= s.HandshakeNS+s.ConnectNS ||
					s.TTFBNS > s.LatencyNS || s.Bytes != len(payload) {
					t.Fatalf("result %+v", s)
				}
			}
		}()
		select {
		case <-done:
		case <-time.After(3 * time.Second):
			t.Fatal("server did not stop")
		}
		if (!test.bad && calls.Load() != 3) || (test.bad && calls.Load() != 1) {
			t.Fatal("request count")
		}
	}
}
