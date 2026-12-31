package main

import (
	"crypto/tls"
	"io"
	"net/http"
	"net/http/httptrace"
	"sync/atomic"
	"time"
)

// One fixed set of counters per edge generation. No per-request records,
// identities, sizes indexed by URL, payload samples or application headers.
type deliveryMeter struct {
	assigned, races, requests, requestErrors                           atomic.Uint64
	probes, confirmed, batched                                         atomic.Uint64
	transfers, responses, responseErrors                               atomic.Uint64
	verified, reused, dials, dialErrors                                atomic.Uint64
	handshakeStarts, handshakes, handshakeNS, handshakeErrors          atomic.Uint64
	reads, readBytes, smallReads, readErrors                           atomic.Uint64
	writes, writeBytes, smallWrites, writeErrors, flushes, flushErrors atomic.Uint64
}

func (m *deliveryMeter) counts() map[string]uint64 {
	counts := map[string]uint64{
		"assigned_new": m.assigned.Load(), "dial_with_reuse": m.races.Load(),
		"request_writes": m.requests.Load(), "request_errors": m.requestErrors.Load(),
		"transfers": m.transfers.Load(), "responses": m.responses.Load(), "response_errors": m.responseErrors.Load(),
		"verified_hybrid": m.verified.Load(), "transport_reuse": m.reused.Load(), "dials": m.dials.Load(), "dial_errors": m.dialErrors.Load(),
		"tls_starts": m.handshakeStarts.Load(), "tls_ok": m.handshakes.Load(), "tls_ns": m.handshakeNS.Load(), "tls_errors": m.handshakeErrors.Load(),
		"reads": m.reads.Load(), "read_bytes": m.readBytes.Load(), "reads_le_4096": m.smallReads.Load(), "read_errors": m.readErrors.Load(),
		"writes": m.writes.Load(), "write_bytes": m.writeBytes.Load(), "writes_le_4096": m.smallWrites.Load(), "write_errors": m.writeErrors.Load(),
		"flushes": m.flushes.Load(), "flush_errors": m.flushErrors.Load(),
	}
	if studyStatic {
		counts["static_probes"] = m.probes.Load()
		counts["static_confirmed"] = m.confirmed.Load()
		counts["static_batched"] = m.batched.Load()
	}
	return counts
}

type measuredPrivate struct {
	http.RoundTripper
	meter *deliveryMeter
}

func (p measuredPrivate) RoundTrip(req *http.Request) (*http.Response, error) {
	m := p.meter
	m.transfers.Add(1)
	// The private target is a single loopback IPv4 endpoint. Record only
	// completed handshake time. A missing or overlapping event fails review.
	origin := time.Now()
	var started atomic.Int64
	// An idle socket can win while a dial for this transfer is underway.
	// Record both events once regardless of callback order. Neither the
	// losing dial nor its handshake means a second request was written.
	var events atomic.Uint32
	const dialled, reused = 1, 2
	mark := func(event uint32) {
		before := events.Or(event)
		if before != dialled|reused && before|event == dialled|reused {
			m.races.Add(1)
		}
	}
	trace := &httptrace.ClientTrace{
		ConnectStart: func(_, _ string) { m.dials.Add(1); mark(dialled) },
		ConnectDone: func(_, _ string, err error) {
			if err != nil {
				m.dialErrors.Add(1)
			}
		},
		GotConn: func(info httptrace.GotConnInfo) {
			if info.Reused {
				m.reused.Add(1)
				mark(reused)
			} else {
				m.assigned.Add(1)
			}
		},
		WroteRequest: func(w httptrace.WroteRequestInfo) {
			m.requests.Add(1)
			if w.Err != nil {
				m.requestErrors.Add(1)
			}
		},
		TLSHandshakeStart: func() {
			m.handshakeStarts.Add(1)
			if !started.CompareAndSwap(0, time.Since(origin).Nanoseconds()+1) {
				m.handshakeErrors.Add(1)
			}
		},
		TLSHandshakeDone: func(state tls.ConnectionState, err error) {
			start := started.Swap(0)
			elapsed := time.Since(origin).Nanoseconds() + 1 - start
			if start == 0 || elapsed <= 0 || err != nil || !state.HandshakeComplete {
				m.handshakeErrors.Add(1)
				return
			}
			m.handshakes.Add(1)
			m.handshakeNS.Add(uint64(elapsed))
		},
	}
	resp, err := p.RoundTripper.RoundTrip(req.WithContext(httptrace.WithClientTrace(req.Context(), trace)))
	if err != nil || resp == nil {
		m.responseErrors.Add(1)
		return resp, err
	}
	m.responses.Add(1)
	if verifiedPrivate(resp.TLS) {
		m.verified.Add(1)
	}
	if resp.Body != nil && resp.Body != http.NoBody {
		resp.Body = measuredRead{resp.Body, m}
	}
	return resp, nil
}

func verifiedPrivate(s *tls.ConnectionState) bool {
	return s != nil && s.HandshakeComplete && len(s.VerifiedChains) > 0 && !s.DidResume &&
		s.Version == tls.VersionTLS13 && s.CurveID == tls.X25519MLKEM768
}

type measuredRead struct {
	io.ReadCloser
	meter *deliveryMeter
}

func (b measuredRead) Read(dst []byte) (int, error) {
	n, err := b.ReadCloser.Read(dst)
	if n > 0 {
		b.meter.reads.Add(1)
		b.meter.readBytes.Add(uint64(n))
		if n <= 4096 {
			b.meter.smallReads.Add(1)
		}
	}
	if err != nil && err != io.EOF {
		b.meter.readErrors.Add(1)
	}
	return n, err
}

type measuredWriter struct {
	http.ResponseWriter
	meter *deliveryMeter
}

func (w measuredWriter) Unwrap() http.ResponseWriter { return w.ResponseWriter }

func (w measuredWriter) Write(p []byte) (int, error) {
	n, err := w.ResponseWriter.Write(p)
	w.meter.writes.Add(1)
	if len(p) <= 4096 {
		w.meter.smallWrites.Add(1)
	}
	if n > 0 {
		w.meter.writeBytes.Add(uint64(n))
	}
	if err != nil || n != len(p) {
		w.meter.writeErrors.Add(1)
	}
	return n, err
}

func (w measuredWriter) FlushError() error {
	w.meter.flushes.Add(1)
	err := http.NewResponseController(w.ResponseWriter).Flush()
	if err != nil {
		w.meter.flushErrors.Add(1)
	}
	return err
}
