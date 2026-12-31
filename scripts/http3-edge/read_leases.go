package main

import (
	"context"
	"errors"
	"io"
	"net/http"
	"sync"
	"sync/atomic"
	"time"
)

const (
	readIdleLimit = maxIdleBackendSockets / 2
	readIdleTime  = time.Second
	readLifetime  = 10 * time.Second
)

// ClientConn bypasses Transport's idle pool. The normal DialContext still
// charges every socket to the shared cap, including those being handshaken.
type readLeases struct {
	dial                                      *http.Transport
	target                                    string
	mu                                        sync.Mutex
	static                                    bool
	stopped                                   bool
	dials, hits, peakIdle                     int
	lateEmptyFresh                            int
	identityDials, identityHits, lateIdentity int
	idle                                      map[*readSource]*parkedRead
	active                                    map[*http.ClientConn]struct{}
}

type readLease struct {
	conn    *http.ClientConn
	scope   readScope
	expires time.Time
	reused  bool
	epoch   uint64
}

type parkedRead struct {
	readLease
	until time.Time
	timer *time.Timer
}

func newReadLeases(t *http.Transport, target string) *readLeases {
	// In Go 1.27.5 NewClientConn skips pool admission, but the HTTP/1
	// close path decrements the pool's per-host count. Keep this dialer
	// separate. Its shared DialContext still enforces the 128 socket cap.
	dial := t.Clone()
	dial.MaxConnsPerHost = 0
	return &readLeases{dial: dial, target: target, idle: make(map[*readSource]*parkedRead),
		active: make(map[*http.ClientConn]struct{})}
}

func (p *readLeases) borrow(ctx context.Context, k readScope) (readLease, error) {
	if err := ctx.Err(); err != nil {
		return readLease{}, err
	}
	p.mu.Lock()
	if p.stopped || k.source == nil || k.source.closed {
		p.mu.Unlock()
		return readLease{}, http.ErrServerClosed
	}
	epoch := k.source.epoch
	item := p.idle[k.source]
	if item != nil && (item.scope == k || p.static) {
		delete(p.idle, k.source)
		item.timer.Stop()
		if item.scope == k && time.Now().Before(item.until) && item.conn.Available() == 1 {
			p.hits++
			if h3Identity && k.identity {
				p.identityHits++
			}
			item.reused = true
			p.active[item.conn] = struct{}{}
			p.mu.Unlock()
			return item.readLease, nil
		}
	} else {
		item = nil
	}
	p.mu.Unlock()
	if item != nil {
		_ = item.conn.Close()
	}

	conn, err := p.dial.NewClientConn(ctx, "https", p.target)
	if err != nil {
		return readLease{}, err
	}
	p.mu.Lock()
	if p.stopped || k.source.closed {
		p.mu.Unlock()
		_ = conn.Close()
		return readLease{}, http.ErrServerClosed
	}
	p.active[conn] = struct{}{}
	p.dials++
	if h3Identity && k.identity {
		p.identityDials++
	}
	p.mu.Unlock()
	return readLease{conn: conn, scope: k, expires: time.Now().Add(readLifetime), epoch: epoch}, nil
}

func (p *readLeases) release(c readLease, reusable bool) {
	p.mu.Lock()
	delete(p.active, c.conn)
	now := time.Now()
	key := c.scope.source
	if p.stopped || !reusable || key.closed || key.epoch != c.epoch || !now.Before(c.expires) || c.conn.Available() != 1 ||
		len(p.idle) >= readIdleLimit || p.idle[key] != nil {
		p.mu.Unlock()
		_ = c.conn.Close()
		return
	}
	until := now.Add(readIdleTime)
	if c.expires.Before(until) {
		until = c.expires
	}
	item := &parkedRead{readLease: c, until: until}
	p.idle[key] = item
	p.peakIdle = max(p.peakIdle, len(p.idle))
	item.timer = time.AfterFunc(time.Until(until), func() {
		p.mu.Lock()
		// A previous timer may be running after the socket was borrowed.
		if p.idle[key] != item {
			p.mu.Unlock()
			return
		}
		delete(p.idle, key)
		p.mu.Unlock()
		_ = c.conn.Close()
	})
	p.mu.Unlock()
}

func (p *readLeases) counts() map[string]int {
	p.mu.Lock()
	defer p.mu.Unlock()
	out := map[string]int{"dials": p.dials, "hits": p.hits, "peak_idle": p.peakIdle,
		"idle": len(p.idle), "active": len(p.active), "idle_limit": readIdleLimit}
	if p.lateEmptyFresh > 0 {
		out["late_empty_fresh"] = p.lateEmptyFresh
	}
	if h3Identity && p.static {
		out["identity_dials"] = p.identityDials
		out["identity_hits"] = p.identityHits
		out["late_identity_fresh"] = p.lateIdentity
	}
	return out
}

func (p *readLeases) close() {
	p.mu.Lock()
	p.stopped = true
	all := make([]*http.ClientConn, 0, len(p.idle)+len(p.active))
	for _, item := range p.idle {
		item.timer.Stop()
		all = append(all, item.conn)
	}
	for cc := range p.active {
		all = append(all, cc)
	}
	clear(p.idle)
	clear(p.active)
	p.mu.Unlock()
	for _, cc := range all {
		_ = cc.Close()
	}
}

// Exactly one RoundTrip on exactly one HTTP/1.1 connection. A stale
// connection may fail. Return that failure to the original proxy.
func (p *readLeases) send(r *http.Request, k readScope) (*http.Response, error) {
	if k.source == nil || r.URL.Scheme != "https" || r.URL.Host != p.target ||
		r.Method != http.MethodGet || r.ContentLength != 0 || (r.Body != nil && r.Body != http.NoBody) {
		if r.Body != nil {
			_ = r.Body.Close()
		}
		return nil, errors.New("invalid private read lease")
	}
	c, err := p.borrow(r.Context(), k)
	if err != nil {
		return nil, err
	}
	if err := r.Context().Err(); err != nil {
		p.release(c, false)
		return nil, err
	}
	var read *staticRead
	var failed *atomic.Bool
	if p.static {
		if h3Identity && k.identity {
			failed, err = identityAttempt(r)
		} else {
			r, read, failed, err = staticAttempt(r, c)
		}
		if err != nil {
			p.release(c, false)
			return nil, err
		}
	}
	resp, err := c.conn.RoundTrip(r)
	if err != nil {
		p.release(c, false)
		return nil, err
	}
	eligible := resp.StatusCode == http.StatusOK && !resp.Close && resp.ProtoMajor == 1
	if p.static && h3Identity && k.identity {
		eligible = eligible && identityResponse(resp)
	} else if p.static {
		confirmed := staticIdentity(resp, read)
		if c.reused && !confirmed && resp.StatusCode >= 200 && resp.StatusCode < 300 {
			_ = resp.Body.Close()
			p.release(c, false)
			return nil, errors.New("missing proof for reused static response")
		}
		eligible = eligible && confirmed && staticSize(resp.ContentLength)
	}
	resp.Body = &readResponse{ReadCloser: resp.Body, owner: p, lease: c,
		ctx: r.Context(), eligible: eligible, failed: failed}
	return resp, nil
}

type readResponse struct {
	io.ReadCloser
	owner     *readLeases
	lease     readLease
	ctx       context.Context
	eligible  bool
	failed    *atomic.Bool
	eof       atomic.Bool
	lastChunk bool
	once      sync.Once
	err       error
}

func (b *readResponse) Read(dst []byte) (int, error) {
	// ReverseProxy closes the body even on a failed downstream Write.
	// Defer EOF after a nonempty final read until the copy loop returns
	// for the next chunk. A short write can never park that connection.
	if b.lastChunk {
		b.eof.Store(true)
		return 0, io.EOF
	}
	n, err := b.ReadCloser.Read(dst)
	if err == io.EOF {
		if n > 0 {
			b.lastChunk = true
			return n, nil
		}
		b.eof.Store(true)
	}
	return n, err
}

func (b *readResponse) Close() error {
	b.once.Do(func() {
		b.err = b.ReadCloser.Close()
		written := b.failed == nil || !b.failed.Load()
		b.owner.release(b.lease, b.eligible && written && b.eof.Load() && b.err == nil && b.ctx.Err() == nil)
	})
	return b.err
}
