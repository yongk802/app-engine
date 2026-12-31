package main

import (
	"context"
	"crypto/tls"
	"io"
	"net/http"
	"net/http/httputil"
	"regexp"
	"strconv"
	"strings"
)

const (
	staticHeader = "X-App-Engine-Lab-Static"
	studyStatic  = batchStatic || leaseStatic
)

var staticPath = regexp.MustCompile(`^/apps/([a-z0-9][a-z0-9-]{0,62})/[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.(json|bin)$`)

type staticKey struct{}
type staticRead struct {
	envelope bridgeContext
	media    string
}

func staticHeaders(h http.Header) bool {
	for name, values := range h {
		if len(values) != 1 {
			return false
		}
		switch name {
		case "Accept", "User-Agent":
		case "Accept-Encoding":
			if values[0] != "identity" {
				return false
			}
		default:
			return false
		}
	}
	return true
}

// This is a request for positive route evidence. It is not proof of a file.
// The private engine still performs its normal checks and discovery.
func staticTarget(p *httputil.ProxyRequest, port int) string {
	r := p.In
	if r.Method != http.MethodGet || r.Close || r.ContentLength > 0 ||
		len(r.TransferEncoding) != 0 || len(r.Trailer) != 0 ||
		r.URL.RawQuery != "" || r.URL.ForceQuery || r.URL.RawPath != "" ||
		r.RequestURI != r.URL.Path || !staticHeaders(r.Header) {
		return ""
	}
	state := r.TLS
	if state == nil || !state.HandshakeComplete || state.DidResume || state.Version != tls.VersionTLS13 ||
		state.CurveID != tls.X25519MLKEM768 {
		return ""
	}
	if !((r.ProtoMajor == 1 && r.ProtoMinor == 1 && state.NegotiatedProtocol == "http/1.1") ||
		(r.ProtoMajor == 2 && state.NegotiatedProtocol == "h2") ||
		(r.ProtoMajor == 3 && state.NegotiatedProtocol == "h3")) {
		return ""
	}
	match := staticPath.FindStringSubmatch(r.URL.Path)
	if match == nil || port < 1 || port > 65535 || state.ServerName != match[1]+".localhost" ||
		r.Host != state.ServerName+":"+strconv.Itoa(port) {
		return ""
	}
	if !staticEmpty(p) {
		return ""
	}
	if match[2] == "json" {
		return "application/json"
	}
	return "application/octet-stream"
}

func staticEmpty(p *httputil.ProxyRequest) bool {
	r, out := p.In, p.Out
	if r.ProtoMajor != 3 {
		return r.ContentLength == 0 && (out.Body == nil || out.Body == http.NoBody)
	}
	// quic-go normally reports unknown length for an empty GET. Only
	// enroll after receiving a clean FIN. Preserve any pending first byte,
	// refused stream or late trailers on the unoptimized path.
	original, _ := r.Context().Value(trailerKey{}).(*http.Header)
	return r.ContentLength == -1 && out.Body != nil && original != nil &&
		emptyRead(out) && len(*original) == 0 && len(r.Trailer) == 0
}

func requestStatic(p *httputil.ProxyRequest, port int, envelope *bridgeContext, meter *deliveryMeter) {
	media := staticTarget(p, port)
	if media == "" {
		return
	}
	envelope.StaticRead = "probe"
	read := &staticRead{*envelope, media}
	ctx := context.WithValue(p.Out.Context(), staticKey{}, read)
	if leaseStatic {
		ctx = bindRead(ctx, p.In, false)
	}
	p.Out = p.Out.WithContext(ctx)
	if traceDelivery && meter != nil {
		meter.probes.Add(1)
	}
}

func oneField(headers http.Header, name, value string) bool {
	fields := headers.Values(name)
	return len(fields) == 1 && fields[0] == value
}

func staticProof(resp *http.Response, read *staticRead) bool {
	return staticSize(resp.ContentLength) && staticIdentity(resp, read)
}

func staticSize(n int64) bool {
	return n >= 64<<10 && n <= 16<<20
}

// Authentication and unambiguous framing are independent of whether
// the new file size still warrants a delivery optimization.
func staticIdentity(resp *http.Response, read *staticRead) bool {
	return read != nil && oneField(resp.Header, staticHeader, read.envelope.RequestID) && simpleFraming(resp, read.media)
}

func simpleFraming(resp *http.Response, media string) bool {
	if resp.StatusCode != http.StatusOK || resp.ProtoMajor != 1 || resp.ProtoMinor != 1 ||
		resp.Body == nil || (resp.Body == http.NoBody && resp.ContentLength != 0) || !verifiedPrivate(resp.TLS) ||
		resp.ContentLength < 0 || resp.Uncompressed ||
		len(resp.TransferEncoding) != 0 || len(resp.Trailer) != 0 ||
		!oneField(resp.Header, "Content-Type", media) ||
		!oneField(resp.Header, "Content-Length", strconv.FormatInt(resp.ContentLength, 10)) {
		return false
	}
	for name := range resp.Header {
		switch strings.ToLower(name) {
		case "content-range", "content-encoding", "transfer-encoding", "set-cookie", "trailer", "upgrade", "content-disposition":
			return false
		}
	}
	return true
}

func confirmedStatic(resp *http.Response, meter *deliveryMeter) {
	if resp.Request == nil {
		return
	}
	ctx := resp.Request.Context()
	read, _ := ctx.Value(staticKey{}).(*staticRead)
	if !staticProof(resp, read) {
		return
	}
	if traceDelivery && meter != nil {
		meter.confirmed.Add(1)
	}
	if batchStatic {
		resp.Body = &staticBody{ReadCloser: resp.Body, ctx: ctx, left: resp.ContentLength}
		if traceDelivery && meter != nil {
			meter.batched.Add(1)
		}
	}
}

// Synchronous only, inside ReverseProxy's existing 32 KiB response loan.
// With no background producer a blocked downstream Write stops private reads.
type staticBody struct {
	io.ReadCloser
	ctx     context.Context
	left    int64
	started bool
}

func (b *staticBody) Read(dst []byte) (int, error) {
	if err := b.ctx.Err(); err != nil {
		return 0, err
	}
	if b.left <= 0 || len(dst) == 0 {
		// Always obtain real EOF (including a deferred lease acknowledgement).
		return b.ReadCloser.Read(dst)
	}
	dst = dst[:min(len(dst), proxyChunkBytes, int(b.left))]
	n, err := b.ReadCloser.Read(dst)
	b.left -= int64(n)
	if !b.started || n == 0 || n == len(dst) || err != nil {
		if n > 0 {
			b.started = true
		}
		return n, err
	}
	if err := b.ctx.Err(); err != nil {
		return n, err
	}
	extra, err := b.ReadCloser.Read(dst[n:])
	b.left -= int64(extra)
	return n + extra, err
}
