package main

import (
	"context"
	"crypto/sha256"
	"io"
	"net/http"
	"net/http/httputil"
	"strings"
	"time"
)

// A nonzero-size token is unique for the life of a single incoming
// connection. It is never supplied by a request or forwarded to Python.
// Both fields are protected by the owning readLeases mutex.
type readSource struct {
	closed bool
	epoch  uint64
}
type sourceKey struct{}
type readKey struct{}
type trailerKey struct{}

func keepOriginalTrailers(r *http.Request) *http.Request {
	// quic-go installs trailers on the original request when Read reaches
	// EOF. WithContext (including diagnostics) makes a shallow copy before
	// that field is replaced. Inspect the provider's field after the probe.
	return r.WithContext(context.WithValue(r.Context(), trailerKey{}, &r.Trailer))
}

func readConnection(ctx context.Context) context.Context {
	return context.WithValue(ctx, sourceKey{}, new(readSource))
}

type readScope struct {
	source   *readSource
	binding  [sha256.Size]byte
	identity bool
}

// Run after the normal proxy rewrite. This decision only selects a socket.
// Every request still sends its own envelope and credentials for authorization.
func scopeRead(p *httputil.ProxyRequest) {
	r, out := p.In, p.Out
	source, _ := r.Context().Value(sourceKey{}).(*readSource)
	if source == nil || r.Method != http.MethodGet || r.Close ||
		r.URL.RawQuery != "" || r.URL.ForceQuery || r.URL.RawPath != "" ||
		!managedProxy(r.URL.Path) ||
		len(r.TransferEncoding) != 0 || len(r.Trailer) != 0 || r.ContentLength > 0 ||
		r.Header.Get("Expect") != "" || r.Header.Get("Trailer") != "" ||
		r.Header.Get("Upgrade") != "" || r.Header.Get("Connection") != "" ||
		len(r.Header.Values("Authorization")) > 1 || len(r.Header.Values("Cookie")) > 1 {
		return
	}
	if r.ContentLength < 0 || r.ProtoMajor == 3 {
		// An ordinary HTTP/3 GET often has no length. Never assume that
		// means empty. A pending, non-empty or erroneous stream stays on
		// the fresh path with the original first read intact.
		original, _ := r.Context().Value(trailerKey{}).(*http.Header)
		if r.ProtoMajor != 3 || r.ContentLength != -1 || original == nil ||
			out.Body == nil || !emptyRead(out) || len(*original) != 0 || len(r.Trailer) != 0 {
			return
		}
	}
	if out.Body != nil && out.Body != http.NoBody {
		return
	}
	// NUL cannot occur in a validated header, host or escaped path.
	// Retain only an in-memory equality token for the idle lifetime.
	input := strings.Join([]string{r.Host, r.URL.EscapedPath(), r.Header.Get("Cookie"),
		r.Header.Get("Authorization")}, "\x00")
	key := readScope{source: source, binding: sha256.Sum256([]byte(input))}
	p.Out = out.WithContext(context.WithValue(out.Context(), readKey{}, key))
}

// Only one byte can be outstanding for an admitted exchange. The request's
// owner closes the original body, including on cancellation. Never change a
// QUIC stream deadline or interrupt parsing a partially received HTTP frame.
type firstRead struct {
	io.ReadCloser
	done    chan struct{}
	first   [1]byte
	n       int
	err     error
	used    bool
	expired bool
}

func (p *firstRead) Read(dst []byte) (int, error) {
	if len(dst) == 0 {
		return 0, nil
	}
	if p.used {
		return p.ReadCloser.Read(dst)
	}
	<-p.done
	p.used = true
	return copy(dst, p.first[:p.n]), p.err
}

func emptyRead(out *http.Request) bool {
	return probeEmpty(out, nil)
}

func probeEmpty(out *http.Request, trailers *http.Header) bool {
	if out.Body == http.NoBody {
		out.ContentLength = 0
		return true
	}
	p := &firstRead{ReadCloser: out.Body, done: make(chan struct{})}
	out.Body = p
	deadline := time.Now().Add(2 * time.Millisecond)
	go func() {
		p.n, p.err = p.ReadCloser.Read(p.first[:])
		close(p.done)
	}()
	timer := time.NewTimer(time.Until(deadline))
	defer timer.Stop()
	select {
	case <-p.done:
		return p.finishProbe(out, trailers, deadline)
	case <-out.Context().Done():
	case <-timer.C:
		p.expired = true
	}
	return false
}

// Select can choose the read even if the timer is already ready. Check
// the monotonic cutoff again before allowing an empty-body dispatch.
// Rejecting a delayed decision conservatively preserves the original read.
func (p *firstRead) finishProbe(out *http.Request, trailers *http.Header, deadline time.Time) bool {
	if !time.Now().Before(deadline) {
		p.expired = true
		return false
	}
	if out.Context().Err() != nil || p.n != 0 || p.err != io.EOF || (trailers != nil && len(*trailers) != 0) {
		return false
	}
	out.Body, out.ContentLength = http.NoBody, 0
	return true
}
