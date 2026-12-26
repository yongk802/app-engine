package main

import (
	"io"
	"sync/atomic"
)

const (
	maxFrontendConnections = 32
	maxRequestStreams      = 16

	maxAdapterPayloadBytes = 16 << 20
	maxStreamPayloadBytes  = 256 << 10
	connectionReceiveBytes = 384 << 10
	streamReceiveBytes     = 128 << 10
	proxyChunkBytes        = 32 << 10

	// Charge the full receive window of every TCP/QUIC connection and
	// one upload and one download copy buffer per admitted request.
	maxExchanges = (maxAdapterPayloadBytes - maxFrontendConnections*connectionReceiveBytes) / (2 * proxyChunkBytes)
)

type resourceGate struct {
	limit    int32
	active   atomic.Int32
	peak     atomic.Int32
	refusals atomic.Uint64
}

func (g *resourceGate) acquire() bool {
	for {
		current := g.active.Load()
		if current >= g.limit {
			g.refusals.Add(1)
			return false
		}
		if g.active.CompareAndSwap(current, current+1) {
			for peak := g.peak.Load(); peak < current+1; peak = g.peak.Load() {
				if g.peak.CompareAndSwap(peak, current+1) {
					break
				}
			}
			return true
		}
	}
}

func (g *resourceGate) release() { g.active.Add(-1) }

type chunkedRequestBody struct {
	io.ReadCloser
	size int
}

func (body chunkedRequestBody) Read(p []byte) (int, error) {
	return body.ReadCloser.Read(p[:min(len(p), body.size)])
}

// ReverseProxy borrows one buffer per synchronous response copy, returning it
// before the exchange releases admission. This bounds allocated and retained
// copy buffers by the size of the exchange gate.
type proxyBuffers struct {
	size      int
	idle      chan []byte
	allocated atomic.Int32
}

func (p *proxyBuffers) Get() []byte {
	select {
	case chunk := <-p.idle:
		return chunk
	default:
		p.allocated.Add(1)
		return make([]byte, p.size)
	}
}

func (p *proxyBuffers) Put(chunk []byte) { p.idle <- chunk }

type edgeGateSnapshot struct {
	Limit   int32  `json:"limit"`
	Active  int32  `json:"active"`
	Peak    int32  `json:"peak"`
	Refused uint64 `json:"refused"`
}

func (g *resourceGate) snapshot() edgeGateSnapshot {
	return edgeGateSnapshot{g.limit, g.active.Load(), g.peak.Load(), g.refusals.Load()}
}
