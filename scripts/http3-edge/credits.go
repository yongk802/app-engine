package main

import (
	"context"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// Only the enrolled, cooperative Linux verifier supplies a credit directory.
// No payload or credential crosses the local acknowledgement socket.
const (
	creditHeader  = "X-App-Engine-Lab-Credit"
	creditQuantum = 16 << 10
	privateWindow = 2 * creditQuantum
	creditTimeout = 10 * time.Second
)

type payloadBudget struct {
	connection, stream, chunk, private, headroom int
}

func budgetFor(directory string) payloadBudget {
	if directory == "" {
		return payloadBudget{connection: connectionReceiveBytes, stream: streamReceiveBytes, chunk: proxyChunkBytes}
	}
	return payloadBudget{connection: 128 << 10, stream: 64 << 10, chunk: creditQuantum, private: privateWindow, headroom: 96 << 10}
}

// One fixed reservation per gate slot. The two private windows extend
// across BOTH links. The ingress stream is included in its connection.
func (b payloadBudget) perExchange() int {
	return 2*b.chunk + 2*b.private + b.headroom
}

func (b payloadBudget) valid() bool {
	return b.stream+b.perExchange() <= maxStreamPayloadBytes &&
		maxFrontendConnections*b.connection+maxExchanges*b.perExchange() <= maxAdapterPayloadBytes
}

func managedProxy(path string) bool {
	rest, ok := strings.CutPrefix(path, "/api/app-engine/sessions/")
	session, suffix, found := strings.Cut(rest, "/")
	return ok && found && session != "" && strings.HasPrefix(suffix, "proxy/")
}

type creditKey struct{}

type creditCounters struct {
	uploadCanceled, uploadCanceledWrapped                                           atomic.Uint64
	engine502, eof, cancel, other, reset, timeout, noAddress                        atomic.Uint64
	opened, closed, uploadWaits, uploadReturns, downloadReturns, invalid, cancelled atomic.Uint64
	active, peak, peakUpload                                                        atomic.Int64
}

// A blocked upload read can surface a closed socket or transport error
// after a frontend cancellation. Attribute that only with independent
// evidence from the actual request context, and retain the wrapped count.
func (c *creditCounters) requestFailure(req *http.Request, err error) {
	if req.Method == http.MethodPost && errors.Is(req.Context().Err(), context.Canceled) {
		c.uploadCanceled.Add(1)
		if !errors.Is(err, context.Canceled) {
			c.uploadCanceledWrapped.Add(1)
		}
		return
	}
	c.failure(err)
}

func (c *creditCounters) failure(err error) {
	var network net.Error
	switch {
	case errors.Is(err, context.Canceled):
		c.cancel.Add(1)
	case errors.Is(err, io.EOF), errors.Is(err, io.ErrUnexpectedEOF):
		c.eof.Add(1)
	case errors.Is(err, syscall.ECONNRESET), errors.Is(err, syscall.EPIPE):
		c.reset.Add(1)
	case errors.Is(err, syscall.EADDRNOTAVAIL):
		c.noAddress.Add(1)
	case errors.As(err, &network) && network.Timeout():
		c.timeout.Add(1)
	default:
		c.other.Add(1)
	}
}

func maximum(counter *atomic.Int64, value int64) {
	for old := counter.Load(); old < value; old = counter.Load() {
		if counter.CompareAndSwap(old, value) {
			return
		}
	}
}

func (c *creditCounters) snapshot(b payloadBudget) map[string]any {
	return map[string]any{
		"quantum_bytes": creditQuantum, "private_window_bytes": b.private,
		"provider_headroom_bytes": b.headroom, "exchange_reservation_bytes": b.perExchange(),
		"opened": c.opened.Load(), "closed": c.closed.Load(), "active": c.active.Load(),
		"peak": c.peak.Load(), "peak_upload_outstanding_bytes": c.peakUpload.Load(),
		"upload_waits": c.uploadWaits.Load(), "upload_acknowledgements": c.uploadReturns.Load(),
		"download_acknowledgements": c.downloadReturns.Load(), "invalid": c.invalid.Load(),
		"cancel_callback_releases":           c.cancelled.Load(),
		"backhaul_cancelled_uploads":         c.uploadCanceled.Load(),
		"backhaul_cancelled_uploads_wrapped": c.uploadCanceledWrapped.Load(),
		"engine_502":                         c.engine502.Load(), "backhaul_eof": c.eof.Load(),
		"backhaul_cancel": c.cancel.Load(), "backhaul_other": c.other.Load(),
		"backhaul_reset": c.reset.Load(), "backhaul_timeout": c.timeout.Load(),
		"backhaul_no_address": c.noAddress.Load(),
	}
}

// Each fresh socket accepts at most one peer. A blocked read, write or
// accept must wake on cancellation, even if the other end never connected.
type exchangeCredit struct {
	name        string
	stats       *creditCounters
	listener    *net.UnixListener
	startAccept sync.Once
	ready       chan struct{}
	acceptErr   error
	mu          sync.Mutex
	peer        net.Conn
	closed      bool
	stop        func() bool
}

func openCredit(ctx context.Context, directory string, stats *creditCounters) (*exchangeCredit, error) {
	name := requestID()
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Net: "unix", Name: filepath.Join(directory, name)})
	if err != nil {
		return nil, err
	}
	x := &exchangeCredit{name: name, listener: listener, stats: stats}
	stats.opened.Add(1)
	maximum(&stats.peak, stats.active.Add(1))
	x.ready = make(chan struct{})
	x.stop = context.AfterFunc(ctx, func() { x.release(true) })
	return x, nil
}

// At most one pending accept per exchange. Upload closure can stop its
// wait without revoking a simultaneous or subsequent response grant.
func (x *exchangeCredit) accept(stopped <-chan struct{}) (net.Conn, error) {
	x.startAccept.Do(func() { go x.attach() })
	select {
	case <-stopped:
		return nil, net.ErrClosed
	case <-x.ready:
		return x.peer, x.acceptErr
	}
}

func (x *exchangeCredit) attach() {
	defer close(x.ready)
	if err := x.listener.SetDeadline(time.Now().Add(creditTimeout)); err != nil {
		x.acceptErr = err
		return
	}
	peer, err := x.listener.AcceptUnix()
	if err != nil {
		x.acceptErr = err
		return
	}
	x.listener.Close()
	x.mu.Lock()
	defer x.mu.Unlock()
	if x.closed {
		peer.Close()
		x.acceptErr = net.ErrClosed
		return
	}
	x.peer = peer
}

func (x *exchangeCredit) release(cancelled bool) {
	x.mu.Lock()
	defer x.mu.Unlock()
	if x.closed {
		return
	}
	x.closed = true
	x.listener.Close()
	if x.peer != nil {
		x.peer.Close()
	}
	x.stats.active.Add(-1)
	x.stats.closed.Add(1)
	if cancelled {
		x.stats.cancelled.Add(1)
	}
}

func (x *exchangeCredit) close() {
	x.stop()
	x.release(false)
	// Prevent late accepts and join the sole worker before the exchange
	// gate can recycle this reservation.
	x.startAccept.Do(func() { x.acceptErr = net.ErrClosed; close(x.ready) })
	<-x.ready
}

type creditUpload struct {
	stopped   chan struct{}
	closeOnce sync.Once
	closeErr  error
	io.ReadCloser
	exchange       *exchangeCredit
	sent, returned uint64
}

func (x *exchangeCredit) upload(body io.ReadCloser) io.ReadCloser {
	return &creditUpload{ReadCloser: body, exchange: x, stopped: make(chan struct{})}
}

func (r *creditUpload) Close() error {
	r.closeOnce.Do(func() {
		x := r.exchange
		x.mu.Lock()
		close(r.stopped)
		if x.peer != nil {
			_ = x.peer.SetReadDeadline(time.Now())
		}
		x.mu.Unlock()
		r.closeErr = r.ReadCloser.Close()
	})
	return r.closeErr
}

func (r *creditUpload) readCredit() (uint64, error) {
	x := r.exchange
	conn, err := x.accept(r.stopped)
	if err != nil {
		return 0, err
	}
	x.mu.Lock()
	select {
	case <-r.stopped:
		err = net.ErrClosed
	default:
		err = conn.SetReadDeadline(time.Now().Add(creditTimeout))
	}
	x.mu.Unlock()
	if err != nil {
		return 0, err
	}
	var value uint64
	if err := binary.Read(conn, binary.BigEndian, &value); err != nil {
		// EOF on the control channel must never truncate a body successfully.
		return 0, errors.New("upload acknowledgement unavailable")
	}
	return value, nil
}

func (r *creditUpload) Read(p []byte) (int, error) {
	select {
	case <-r.stopped:
		return 0, net.ErrClosed
	default:
	}
	if len(p) == 0 {
		return 0, nil
	}
	x := r.exchange
	if r.sent-r.returned == privateWindow {
		x.stats.uploadWaits.Add(1)
		value, err := r.readCredit()
		if err != nil {
			return 0, err
		}
		if value != r.returned+creditQuantum || value > r.sent {
			x.stats.invalid.Add(1)
			return 0, errors.New("invalid upload acknowledgement")
		}
		r.returned = value
		x.stats.uploadReturns.Add(1)
	}
	free := privateWindow - int(r.sent-r.returned)
	n, err := r.ReadCloser.Read(p[:min(len(p), creditQuantum, free)])
	r.sent += uint64(n)
	maximum(&x.stats.peakUpload, int64(r.sent-r.returned))
	return n, err
}

type creditDownload struct {
	io.ReadCloser
	exchange *exchangeCredit
	received uint64
}

// ReverseProxy reads into the independently charged synchronous response
// buffer. A blocked frontend Write prevents its next Read and further grants.
func (r *creditDownload) Read(p []byte) (int, error) {
	n, err := r.ReadCloser.Read(p[:min(len(p), creditQuantum)])
	previous := r.received
	r.received += uint64(n)
	if r.received/creditQuantum > previous/creditQuantum {
		conn, openErr := r.exchange.accept(nil)
		if openErr != nil {
			return n, openErr
		}
		if e := conn.SetWriteDeadline(time.Now().Add(creditTimeout)); e != nil {
			return n, e
		}
		if e := binary.Write(conn, binary.BigEndian, r.received/creditQuantum*creditQuantum); e != nil {
			return n, e
		}
		r.exchange.stats.downloadReturns.Add(1)
	}
	return n, err
}
