package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"io"
	"math/big"
	"net"
	"net/http"
	"net/http/httptrace"
	"testing"
	"time"
)

// Pass one in-memory stream to net/http, without a socket or DNS.
type singlePipe struct {
	net.Conn
	accepted bool
}

func (p *singlePipe) Accept() (net.Conn, error) {
	if p.accepted {
		return nil, net.ErrClosed
	}
	p.accepted = true
	return p.Conn, nil
}
func (p *singlePipe) Addr() net.Addr { return p.LocalAddr() }
func (p *singlePipe) Close() error   { return nil }

func memoryTLS(t *testing.T) (tls.Certificate, *x509.CertPool) {
	t.Helper()
	pub, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	cert := &x509.Certificate{
		SerialNumber: big.NewInt(1), DNSNames: []string{"localhost", "transport-benchmark.localhost"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		KeyUsage: x509.KeyUsageDigitalSignature,
	}
	raw, err := x509.CreateCertificate(rand.Reader, cert, cert, pub, key)
	if err != nil {
		t.Fatal(err)
	}
	leaf, err := x509.ParseCertificate(raw)
	if err != nil {
		t.Fatal(err)
	}
	pool := x509.NewCertPool()
	pool.AddCert(leaf)
	return tls.Certificate{Certificate: [][]byte{raw}, PrivateKey: key}, pool
}

// Exercise standard library TLS, ALPN and actual httptrace hooks in both
// protocol implementations. The dialer replaces only the TCP wire.
func TestMemoryHTTP(t *testing.T) {
	cert, roots := memoryTLS(t)
	for _, protocol := range []string{"plain", "h1", "h2"} {
		t.Run(protocol, func(t *testing.T) {
			c := fixture(t, protocol, "warm", "small_json")
			client, server := net.Pipe()
			defer server.Close()
			defer client.Close()
			serve := http.HandlerFunc(func(out http.ResponseWriter, r *http.Request) {
				if r.Host != c.authority || r.URL.Path != "/api/engine" ||
					r.Header.Get("Accept-Encoding") != "identity" || r.TLS != nil && r.TLS.ServerName != c.host {
					out.WriteHeader(400)
					return
				}
				_, _ = io.WriteString(out, identity)
			})
			peer := &http.Server{
				TLSConfig: &tls.Config{Certificates: []tls.Certificate{cert}, SessionTicketsDisabled: true},
				Handler:   serve,
			}
			go func() {
				l := &singlePipe{Conn: server}
				if c.alpn == "" {
					_ = peer.Serve(l)
				} else {
					_ = peer.ServeTLS(l, "", "")
				}
			}()
			dial := func(ctx context.Context, network, addr string) (net.Conn, error) {
				trace := httptrace.ContextClientTrace(ctx)
				trace.ConnectStart(network, addr)
				time.Sleep(time.Microsecond)
				trace.ConnectDone(network, addr, nil)
				return client, nil
			}
			w := worker{cell: c, open: func() connection { return c.transport(roots, dial) }}
			defer w.close()
			ctx, cancel := context.WithTimeout(t.Context(), 2*time.Second)
			defer cancel()
			for _, reuse := range []bool{false, true} {
				s := w.measure(ctx, reuse)
				if s.Error != "" || s.TTFBNS <= 0 || s.Reused != reuse || s.Bytes != len(identity) || (s.HandshakeNS > 0) != (c.alpn != "" && !reuse) {
					t.Fatalf("observations %+v", s)
				}
			}
		})
	}
}
