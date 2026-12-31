package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
)

// A static lease is a single authenticated, single-attempt private socket.
// Neither this token nor the socket confers application access.
func bindRead(ctx context.Context, r *http.Request, identity bool) context.Context {
	source, _ := ctx.Value(sourceKey{}).(*readSource)
	if source == nil {
		return ctx
	}
	// Only the allowlisted, credential-free fields reach this point. Incoming
	// HTTP field values cannot contain NUL. The raw fields are not retained.
	binding := strings.Join([]string{r.Host, r.URL.Path, r.Header.Get("Accept"), r.Header.Get("User-Agent"),
		r.Header.Get("Accept-Encoding")}, "\x00")
	k := readScope{source: source, binding: sha256.Sum256([]byte(binding)), identity: identity}
	return context.WithValue(ctx, readKey{}, k)
}

type failureKey struct{}

// Count a late, clean empty FIN only after a successful ordinary fresh
// round trip. Never block the response, infer a missing event or retry.
func (p *readLeases) recordLateFIN(r *http.Request, resp *http.Response) {
	first, _ := r.Body.(*firstRead)
	if first == nil || !first.expired || r.Context().Err() != nil ||
		resp == nil || resp.StatusCode != http.StatusOK || !verifiedPrivate(resp.TLS) {
		return
	}
	identity := h3Identity && r.URL.Path == enginePath && identityResponse(resp)
	if !identity && (!staticPath.MatchString(r.URL.Path) || !staticSize(resp.ContentLength)) {
		return
	}
	select {
	case <-first.done:
		original, _ := r.Context().Value(trailerKey{}).(*http.Header)
		if first.n == 0 && first.err == io.EOF && original != nil && len(*original) == 0 && len(r.Trailer) == 0 {
			p.mu.Lock()
			if identity {
				p.lateIdentity++
			} else {
				p.lateEmptyFresh++
			}
			p.mu.Unlock()
		}
	default:
	}
}

type staticWriter struct {
	http.ResponseWriter
	failed *atomic.Bool
}

func (w staticWriter) Unwrap() http.ResponseWriter { return w.ResponseWriter }

func (w staticWriter) Write(p []byte) (int, error) {
	n, err := w.ResponseWriter.Write(p)
	if err != nil || n != len(p) {
		w.failed.Store(true)
	}
	return n, err
}

func (w staticWriter) FlushError() error {
	// The proxy ignores flush errors. Keep the failure for lease retirement
	// even if the server has not yet propagated a disconnect to the context.
	err := http.NewResponseController(w.ResponseWriter).Flush()
	if err != nil {
		w.failed.Store(true)
	}
	return err
}

func watchStaticWrites(w http.ResponseWriter, r *http.Request) (http.ResponseWriter, *http.Request) {
	failed := new(atomic.Bool)
	return staticWriter{w, failed}, r.WithContext(context.WithValue(r.Context(), failureKey{}, failed))
}

// TCP server connection contexts can outlive their sockets. A close or
// hijack retires the corresponding idle lease immediately. In-flight reads
// still follow normal request cancellation and cannot return to this pool.
func (p *readLeases) watchTCP(server *http.Server) {
	var sources sync.Map
	attach := server.ConnContext
	server.ConnContext = func(ctx context.Context, c net.Conn) context.Context {
		ctx = attach(ctx, c)
		sources.Store(c, ctx.Value(sourceKey{}).(*readSource))
		return ctx
	}
	server.ConnState = func(c net.Conn, state http.ConnState) {
		if state == http.StateClosed || state == http.StateHijacked {
			if key, ok := sources.LoadAndDelete(c); ok {
				p.retire(key.(*readSource), true)
			}
		}
	}
}

func (p *readLeases) retire(source *readSource, closed bool) {
	p.mu.Lock()
	source.closed = source.closed || closed
	source.epoch++
	idle := p.idle[source]
	if idle != nil {
		delete(p.idle, source)
		idle.timer.Stop()
	}
	p.mu.Unlock()
	if idle != nil {
		_ = idle.conn.Close()
	}
}

func staticAttempt(r *http.Request, c readLease) (*http.Request, *staticRead, *atomic.Bool, error) {
	read, _ := r.Context().Value(staticKey{}).(*staticRead)
	failed, _ := r.Context().Value(failureKey{}).(*atomic.Bool)
	if read == nil || failed == nil || read.envelope.StaticRead != "probe" ||
		read.envelope.Authority != r.Host || failed.Load() {
		return nil, nil, nil, errors.New("missing static routing evidence")
	}
	if !c.reused {
		return r, read, failed, nil
	}
	// Old engines reject the extended envelope. The new ingress denies
	// dispatch on rebinding. Never change a caller-owned request in place.
	next := r.Clone(r.Context())
	env := read.envelope
	env.StaticRead = "lease"
	next.Header.Set(contextHeader, env.encode())
	return next, read, failed, nil
}
