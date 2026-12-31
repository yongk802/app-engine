package main

import (
	"context"
	"crypto/tls"
	"errors"
	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
	"github.com/quic-go/quic-go/qlog"
	"github.com/quic-go/quic-go/qlogwriter"
	"sync/atomic"
	"testing"
)

// Count only packet events for the synthetic incompatible client. Neither
// packet bodies, error strings, addresses nor QLOG records are persisted.
type rejectionCount struct {
	sent, received, retry, dropped, closed atomic.Int32
}

func (r *rejectionCount) AddProducer() qlogwriter.Recorder { return r }
func (r *rejectionCount) Close() error                     { return nil }
func (r *rejectionCount) RecordEvent(event qlogwriter.Event) {
	switch e := event.(type) {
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

func (r *rejectionCount) client(cfg *tls.Config) *http3.Transport {
	return &http3.Transport{TLSClientConfig: cfg, QUICConfig: &quic.Config{
		Tracer: func(context.Context, bool, quic.ConnectionID) qlogwriter.Trace { return r },
	}}
}

func (r *rejectionCount) check(t *testing.T, err error) {
	t.Helper()
	// A transport failure or local deadline alone cannot establish refusal.
	// QUIC CRYPTO_ERROR 0x100 + TLS handshake_failure alert 40.
	var terr *quic.TransportError
	if errors.As(err, &terr) && terr.Remote && terr.ErrorCode == 0x100+40 {
		return
	}
	t.Fatalf("missing remote handshake refusal (deadline=%t sent=%d received=%d retry=%d drops=%d closed=%d)",
		errors.Is(err, context.DeadlineExceeded), r.sent.Load(), r.received.Load(), r.retry.Load(), r.dropped.Load(), r.closed.Load())
}
