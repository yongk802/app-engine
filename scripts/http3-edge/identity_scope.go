package main

import (
	"crypto/tls"
	"errors"
	"net/http"
	"net/http/httputil"
	"strconv"
	"sync/atomic"
)

const enginePath = "/api/engine"

// Match the one fixed read-only JSON route, on its own authenticated
// authority. No caller-provided credential, query or application path.
func scopeIdentity(p *httputil.ProxyRequest, port int) {
	r, out := p.In, p.Out
	state := r.TLS
	if r.Method != http.MethodGet || r.Close || r.ProtoMajor != 3 || r.ProtoMinor != 0 ||
		r.URL.Path != enginePath || r.URL.RawPath != "" || r.RequestURI != enginePath ||
		r.URL.ForceQuery || r.URL.RawQuery != "" || !staticHeaders(r.Header) ||
		r.ContentLength != -1 || len(r.TransferEncoding) != 0 || len(r.Trailer) != 0 ||
		out.Body == nil || out.Body == http.NoBody || port < 1 || port > 65535 ||
		state == nil || !state.HandshakeComplete || state.DidResume || state.Version != tls.VersionTLS13 ||
		state.CurveID != tls.X25519MLKEM768 || state.NegotiatedProtocol != "h3" ||
		state.ServerName != "localhost" || r.Host != "localhost:"+strconv.Itoa(port) {
		return
	}
	source, _ := r.Context().Value(sourceKey{}).(*readSource)
	failed, _ := r.Context().Value(failureKey{}).(*atomic.Bool)
	original, _ := r.Context().Value(trailerKey{}).(*http.Header)
	if source == nil || failed == nil || original == nil || !probeEmpty(out, original) {
		return
	}
	// No static claim or capability is added. The request passes through
	// all normal middleware with a new envelope and response every time.
	p.Out = out.WithContext(bindRead(out.Context(), r, true))
}

func identityAttempt(r *http.Request) (*atomic.Bool, error) {
	failed, _ := r.Context().Value(failureKey{}).(*atomic.Bool)
	if !h3Identity || failed == nil || failed.Load() || r.Context().Value(staticKey{}) != nil ||
		r.URL.EscapedPath() != enginePath || r.URL.RawQuery != "" || r.URL.ForceQuery ||
		r.Header.Get(contextHeader) == "" || r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
		return nil, errors.New("invalid private identity read")
	}
	return failed, nil
}

func identityResponse(resp *http.Response) bool {
	return resp.ContentLength > 0 && resp.ContentLength <= 4096 &&
		len(resp.Header.Values(staticHeader)) == 0 && simpleFraming(resp, "application/json")
}
