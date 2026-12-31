package main

import (
	"context"
	"crypto/tls"
	"errors"
	"net"
	"sync/atomic"
	"testing"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
	"github.com/quic-go/quic-go/qlog"
	"github.com/quic-go/quic-go/qlogwriter"
)

// Keep counts and socket checks for synthetic clients. Never retain
// packet bodies, addresses or qlog events.
type rejectionCount struct {
	sent, received, retry, dropped, closed atomic.Int32
	started, samePort, localOnly           atomic.Bool
}

func (r *rejectionCount) AddProducer() qlogwriter.Recorder { return r }
func (r *rejectionCount) Close() error                     { return nil }
func (r *rejectionCount) RecordEvent(event qlogwriter.Event) {
	switch e := event.(type) {
	case qlog.StartedConnection:
		local := max(e.Local.IPv4.Port(), e.Local.IPv6.Port())
		remote := max(e.Remote.IPv4.Port(), e.Remote.IPv6.Port())
		r.started.Store(local > 0 && remote > 0)
		r.samePort.Store(local != 0 && local == remote)
		r.localOnly.Store(e.Local.IPv4.Addr().IsLoopback())
	case qlog.PacketSent:
		r.sent.Add(1)
	case qlog.PacketReceived:
		r.received.Add(1)
		if e.Header.PacketType == qlog.PacketTypeRetry {
			r.retry.Add(1)
		}
	case qlog.PacketDropped:
		r.dropped.Add(1)
	case qlog.ConnectionClosed:
		r.closed.Add(1)
	}
}

// Pin the source socket to IPv4 loopback, matching the test listener and
// the timed H3 client. The provider's dual-stack wildcard source can be
// assigned the same port as the IPv4 listener on the reference Mac.
func localH3(t *testing.T, address string, settings *tls.Config) *http3.Transport {
	t.Helper()
	if !loopbackAddress(address, false) {
		t.Fatal("expected loopback target")
	}
	target, err := net.ResolveUDPAddr("udp4", address)
	if err != nil {
		t.Fatal(err)
	}
	transport := policyTransport(t)
	if transport.Conn.LocalAddr().String() == address {
		t.Fatal("duplicate local client tuple")
	}
	return &http3.Transport{
		TLSClientConfig: settings,
		Dial: func(ctx context.Context, host string, config *tls.Config, options *quic.Config) (*quic.Conn, error) {
			if host != address {
				return nil, errors.New("unexpected fixture destination")
			}
			return transport.DialEarly(ctx, target, config, options)
		},
	}
}

func (r *rejectionCount) client(t *testing.T, address string, cfg *tls.Config) *http3.Transport {
	client := localH3(t, address, cfg)
	client.QUICConfig = &quic.Config{
		Tracer: func(context.Context, bool, quic.ConnectionID) qlogwriter.Trace { return r },
	}
	return client
}

func (r *rejectionCount) verifiedSocket() bool {
	return r.started.Load() && !r.samePort.Load() && r.localOnly.Load()
}

func (r *rejectionCount) failure(t *testing.T, reason string, err error) {
	t.Helper()
	t.Fatalf("%s (deadline=%t sent=%d received=%d retry=%d drops=%d closed=%d seen=%t same=%t loopback=%t)",
		reason, errors.Is(err, context.DeadlineExceeded), r.sent.Load(), r.received.Load(),
		r.retry.Load(), r.dropped.Load(), r.closed.Load(), r.started.Load(), r.samePort.Load(), r.localOnly.Load())
}

func (r *rejectionCount) refused(err error) bool {
	// A transport failure or local deadline alone cannot establish refusal.
	// QUIC CRYPTO_ERROR 0x100 + TLS handshake_failure alert 40.
	var terr *quic.TransportError
	return r.verifiedSocket() && !errors.Is(err, context.DeadlineExceeded) &&
		errors.As(err, &terr) && terr.Remote && terr.ErrorCode == 0x100+40
}

func TestOnlyRemoteHandshakeFailureProvesRejection(t *testing.T) {
	r := new(rejectionCount)
	r.started.Store(true)
	r.localOnly.Store(true)
	for _, err := range []error{nil, context.DeadlineExceeded, context.Canceled, net.ErrClosed,
		&quic.TransportError{ErrorCode: 0x128}, &quic.TransportError{Remote: true, ErrorCode: 0x129}} {
		if r.refused(err) {
			t.Fatal("unverified refusal")
		}
	}
	peer := &quic.TransportError{Remote: true, ErrorCode: 0x128}
	if !r.refused(peer) {
		t.Fatal("missing peer refusal")
	}
	r.samePort.Store(true)
	if r.refused(peer) {
		t.Fatal("accepted duplicate tuple")
	}

}
