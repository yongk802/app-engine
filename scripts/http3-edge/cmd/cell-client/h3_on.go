//go:build appengine_cellh3

package main

import (
	"crypto/tls"
	"crypto/x509"
	"errors"
	"net"
	"net/http"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

const enableH3 = true

// Each worker owns its UDP socket, one QUIC connection, and the HTTP/3
// client bound to it. No pooled redials, redirects, early data or retries.
type h3Client struct {
	cell
	roots     *x509.CertPool
	udp       *net.UDPConn
	transport *quic.Transport
	quic      *quic.Conn
	http      *http3.ClientConn
	attempted bool
	event     h3Event
}

func openH3(c cell, roots *x509.CertPool) connection {
	return &h3Client{cell: c, roots: roots}
}

func (c *h3Client) CloseIdleConnections() {
	if c.quic != nil {
		_ = c.quic.CloseWithError(0, "")
	}
	if c.transport != nil {
		_ = c.transport.Close()
	}
	if c.udp != nil {
		_ = c.udp.Close()
	}
}

func (c *h3Client) dial(r *http.Request) error {
	if c.attempted {
		return errors.New("second QUIC dial refused")
	}
	c.attempted = true
	target, err := net.ResolveUDPAddr("udp4", c.target)
	if err != nil || !target.IP.Equal(net.IPv4(127, 0, 0, 1)) || target.Port < 1024 {
		return errors.New("invalid loopback target")
	}
	start := time.Now()
	c.event.dials++
	c.udp, err = net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		return err
	}
	c.transport = &quic.Transport{Conn: c.udp}
	c.event.bindNS = time.Since(start).Nanoseconds()
	policy := &tls.Config{RootCAs: c.roots, ServerName: c.host, MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
		NextProtos: []string{http3.NextProtoH3}, CurvePreferences: []tls.CurveID{tls.X25519MLKEM768},
		SessionTicketsDisabled: true, VerifyConnection: c.verifyTLS}
	c.event.handshakes++
	start = time.Now()
	c.quic, err = c.transport.Dial(r.Context(), target, policy, &quic.Config{HandshakeIdleTimeout: timeout, MaxIdleTimeout: timeout})
	if err != nil {
		return err
	}
	c.event.handshakeNS = time.Since(start).Nanoseconds()
	state := c.quic.ConnectionState()
	if state.Used0RTT || !state.TLS.HandshakeComplete || c.verifyTLS(state.TLS) != nil {
		return errors.New("unverified handshake")
	}
	provider := &http3.Transport{DisableCompression: true, MaxResponseHeaderBytes: 64 << 10}
	c.http = provider.NewClientConn(c.quic)
	return nil
}

func (c *h3Client) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.Method != "GET" || r.URL.String() != c.url || r.Host != c.authority || r.Body != nil {
		return nil, errors.New("unexpected HTTP/3 request")
	}
	c.event = h3Event{reused: c.http != nil}
	if c.http == nil {
		if err := c.dial(r); err != nil {
			return nil, err
		}
	}
	c.event.id = c.quic
	return c.http.RoundTrip(r)
}

func (c *h3Client) lastH3Event() h3Event { return c.event }
