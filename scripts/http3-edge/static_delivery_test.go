package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"strings"
	"testing"
	"time"
)

func TestStaticBootstrap(t *testing.T) {
	cfg := config{Version: 1, Generation: testGeneration, Listen: "127.0.0.1:0", Upstream: "https://127.0.0.1:42000"}
	check := func(want bool) {
		t.Helper()
		frame, _ := json.Marshal(cfg)
		_, _, err := readConfig(bufio.NewReaderSize(bytes.NewReader(append(frame, '\n')), maxBootstrapBytes))
		if (err == nil) != want {
			t.Fatalf("unexpected admission %v", err)
		}
	}
	check(true)
	cfg.StaticLab = true
	check(false)
	cfg.TLSProfile = hybridRequired
	check(studyStatic && !studyPrivateReads)
	cfg.CreditDir = creditRoot(t)
	check(false)
}

const staticTestPath = "/apps/demo/file.json"
const staticTestHost = "demo.localhost:9031"

func staticExample() *http.Request {
	r := httptest.NewRequest("GET", staticTestPath, nil)
	r.RemoteAddr = "127.0.0.1:1234"
	r.Host = staticTestHost
	r.TLS = &tls.ConnectionState{HandshakeComplete: true, Version: tls.VersionTLS13, CurveID: tls.X25519MLKEM768,
		ServerName: "demo.localhost", NegotiatedProtocol: "http/1.1"}
	r.Header.Set("Accept-Encoding", "identity")
	return r
}

func staticPair(r *http.Request) *httputil.ProxyRequest {
	return &httputil.ProxyRequest{In: r, Out: r.Clone(r.Context())}
}

func TestStaticTarget(t *testing.T) {
	r := staticExample()
	if staticTarget(staticPair(r), 9031) != "application/json" {
		t.Fatal("valid H1")
	}
	r.ProtoMajor = 2
	r.TLS.NegotiatedProtocol = "h2"
	r.URL.Path = "/apps/demo/dl.bin"
	r.RequestURI = r.URL.Path
	if staticTarget(staticPair(r), 9031) != "application/octet-stream" {
		t.Fatal("valid H2")
	}
	for _, field := range []string{"Cookie", "Authorization", "Range", "X-Other", "Upgrade", "X-App-Engine-Lab-Static",
		"X-App-Engine-Lab-Context", "If-Modified-Since", "TE", "Content-Length", "Accept-Encoding", "Connection"} {
		r := staticExample()
		r.Header.Add(field, "")
		if staticTarget(staticPair(r), 9031) != "" {
			t.Fatal("accepted header", field)
		}
	}
	for i, mutate := range []func(*http.Request){
		func(r *http.Request) { r.Method = "HEAD" },
		func(r *http.Request) { r.Body = io.NopCloser(strings.NewReader("x")) },
		func(r *http.Request) { r.Trailer = http.Header{"X-Test": nil} },
		func(r *http.Request) { r.ContentLength = -1 },
		func(r *http.Request) { r.TransferEncoding = []string{"chunked"} },
		func(r *http.Request) { r.Close = true },
		func(r *http.Request) { r.URL.ForceQuery = true },
		func(r *http.Request) { r.URL.RawPath = r.URL.Path },
		func(r *http.Request) { r.URL.RawQuery = "x=1" },
		func(r *http.Request) { r.Host = "other.localhost:9031" },
		func(r *http.Request) { r.TLS.ServerName = "other.localhost" },
		func(r *http.Request) { r.TLS.CurveID = tls.X25519 },
		func(r *http.Request) { r.TLS.DidResume = true },
		func(r *http.Request) { r.TLS.NegotiatedProtocol = "h2" },
		func(r *http.Request) { r.Header.Set("Accept-Encoding", "br") },
		func(r *http.Request) { r.ProtoMajor = 3; r.TLS.NegotiatedProtocol = "h3" },
	} {
		r := staticExample()
		mutate(r)
		if staticTarget(staticPair(r), 9031) != "" {
			t.Fatal("accepted variation", i)
		}
	}
	for _, path := range []string{"/api/mcp", "/api/engine", "/apps/demo/../x.json", "/apps/demo//x.bin",
		"/apps/demo/other/x.json", "/apps/demo/file.js", "/apps/other/file.json", "/apps/demo/file%2ejson"} {
		r := staticExample()
		r.RequestURI, r.URL.Path = path, path
		if staticTarget(staticPair(r), 9031) != "" {
			t.Fatal("unexpected path", path)
		}
	}
}

func TestStaticReadCompletionRequiresLiveDeadline(t *testing.T) {
	for _, tc := range []struct {
		label                       string
		n                           int
		delta                       time.Duration
		canceled, eligible, expired bool
	}{
		{"on time", 0, time.Second, false, true, false},
		{"expired", 0, -time.Second, false, false, true},
		{"exact cutoff", 0, 0, false, false, true},
		{"expired data", 1, -time.Second, false, false, true},
		{"canceled", 0, time.Second, true, false, false},
	} {
		t.Run(tc.label, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			if tc.canceled {
				cancel()
			}
			out := httptest.NewRequestWithContext(ctx, "GET", "/api/engine", nil)
			first := &firstRead{ReadCloser: io.NopCloser(strings.NewReader("")), done: make(chan struct{}),
				first: [1]byte{'x'}, n: tc.n, err: io.EOF}
			close(first.done)
			out.Body, out.ContentLength = first, -1
			header := http.Header{}
			// Model select choosing completion even with the timer ready.
			if first.finishProbe(out, &header, time.Now().Add(tc.delta)) != tc.eligible || first.expired != tc.expired {
				t.Fatal("incorrect completion classification")
			}
			if tc.eligible {
				if out.Body != http.NoBody || out.ContentLength != 0 {
					t.Fatal("missing canonical empty body")
				}
				return
			}
			if out.Body != first || out.ContentLength != -1 {
				t.Fatal("fallback body changed")
			}
			got, err := io.ReadAll(out.Body)
			if err != nil || !bytes.Equal(got, first.first[:tc.n]) {
				t.Fatal("fallback body lost")
			}
		})
	}
}

func TestStaticH3OnlyAfterConfirmedEmptyEnd(t *testing.T) {
	for _, which := range []string{"empty", "data", "trailer", "canceled", "pending"} {
		t.Run(which, func(t *testing.T) {
			r := staticExample()
			r.ProtoMajor, r.ProtoMinor = 3, 0
			r.TLS.NegotiatedProtocol = "h3"
			r.ContentLength = -1
			r.Body = io.NopCloser(strings.NewReader(""))
			var writer *io.PipeWriter
			switch which {
			case "data":
				r.Body = io.NopCloser(strings.NewReader("some"))
			case "trailer":
				r.Body = io.NopCloser(resourceReader(func([]byte) (int, error) {
					r.Trailer = http.Header{"Late": {"trailer"}}
					return 0, io.EOF
				}))
			case "canceled":
				r.Body = io.NopCloser(resourceReader(func([]byte) (int, error) { return 0, context.Canceled }))
			case "pending":
				r.Body, writer = io.Pipe()
			}
			in, _ := beginObservation(keepOriginalTrailers(r))
			pair := staticPair(in)
			target := staticTarget(pair, 9031)
			if which == "empty" {
				if target != "application/json" || pair.Out.ContentLength != 0 || pair.Out.Body != http.NoBody {
					t.Error("missing empty FIN")
				}
				return
			}
			if target != "" {
				t.Fatal("unverified request enrolled")
			}
			if which == "pending" {
				go func() { defer writer.Close(); _, _ = io.WriteString(writer, "some") }()
			}
			data, err := io.ReadAll(pair.Out.Body)
			defer pair.Out.Body.Close()
			if (which == "data" || which == "pending") && (err != nil || string(data) != "some") {
				t.Fatal("lost request data")
			}
			if which == "trailer" && r.Trailer.Get("Late") != "trailer" {
				t.Fatal("trailer lost")
			}
			if which == "canceled" && err != context.Canceled {
				t.Fatal("cancellation lost")
			}
		})
	}
}

func testStaticResponse(id string) *http.Response {
	return &http.Response{StatusCode: 200, ProtoMajor: 1, ProtoMinor: 1, ContentLength: 65536,
		Body: io.NopCloser(bytes.NewReader(make([]byte, 65536))),
		TLS: &tls.ConnectionState{HandshakeComplete: true, Version: tls.VersionTLS13, CurveID: tls.X25519MLKEM768,
			VerifiedChains: [][]*x509.Certificate{{{}}}},
		Header: http.Header{staticHeader: {id}, "Content-Type": {"application/json"}, "Content-Length": {"65536"}}}
}

func TestStaticRequiresProof(t *testing.T) {
	read := &staticRead{bridgeContext{RequestID: testGeneration}, "application/json"}
	if !staticProof(testStaticResponse(testGeneration), read) {
		t.Fatal("valid evidence rejected")
	}
	for i, mutate := range []func(*http.Response){
		func(r *http.Response) { r.Header.Del(staticHeader) },
		func(r *http.Response) { r.Header.Set(staticHeader, requestID()) },
		func(r *http.Response) { r.Header.Add(staticHeader, testGeneration) },
		func(r *http.Response) { r.Header.Set("Content-Type", "text/event-stream") },
		func(r *http.Response) { r.Header.Set("Content-Type", "application/octet-stream") },
		func(r *http.Response) { r.Header.Add("Content-Length", "65536") },
		func(r *http.Response) { r.ContentLength++ },
		func(r *http.Response) { r.StatusCode = 206 },
		func(r *http.Response) { r.Header.Set("Set-Cookie", "") },
		func(r *http.Response) { r.Header.Set("Content-Encoding", "gzip") },
		func(r *http.Response) { r.Trailer = http.Header{"X-Test": nil} },
		func(r *http.Response) { r.TransferEncoding = []string{"chunked"} },
		func(r *http.Response) { r.TLS.VerifiedChains = nil },
		func(r *http.Response) { r.TLS.CurveID = tls.X25519 },
		func(r *http.Response) { r.TLS.DidResume = true },
	} {
		r := testStaticResponse(testGeneration)
		mutate(r)
		if staticProof(r, read) {
			t.Fatal("accepted variation", i)
		}
	}
}

func TestStaticBoundedFirstReadAndCancellation(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), time.Second)
	defer cancel()
	calls := make(chan int, 5)
	finish := make(chan struct{})
	underlying := trackedBody{resourceReader(func(p []byte) (int, error) {
		calls <- len(p)
		if len(calls) > 1 {
			<-ctx.Done()
			return 0, ctx.Err()
		}
		return copy(p, "a"), nil
	}), finish}
	b := staticBody{ReadCloser: underlying, ctx: ctx, left: 100000}
	p := make([]byte, 128<<10)
	if n, err := b.Read(p); err != nil || n != 1 || p[0] != 'a' || ctx.Err() != nil {
		t.Fatal("blocked first data")
	}
	cancel()
	if _, err := b.Read(p); !errors.Is(err, context.Canceled) {
		t.Fatal("read after cancellation")
	}
	if b.Close() != nil || len(calls) != 1 || <-calls != proxyChunkBytes {
		t.Fatal("read ahead or unbounded loan")
	}
	<-finish
}

func TestStaticSecondRead(t *testing.T) {
	for _, tc := range []struct {
		n   int
		err error
	}{{1, io.EOF}, {1, io.ErrUnexpectedEOF}, {0, io.ErrClosedPipe}, {0, nil}} {
		count := 0
		b := staticBody{ctx: t.Context(), left: 4, started: true, ReadCloser: io.NopCloser(resourceReader(func(dst []byte) (int, error) {
			count++
			if count == 1 {
				return copy(dst, "ab"), nil
			}
			if len(dst) != 2 || count != 2 {
				t.Fatal("read beyond remaining")
			}
			dst[0] = 'c'
			return tc.n, tc.err
		}))}
		buf := make([]byte, 32)
		n, err := b.Read(buf)
		if n != 2+tc.n || err != tc.err || string(buf[:n]) != "abc"[:n] {
			t.Fatal("changed error or bytes")
		}
	}
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	calls := 0
	b := staticBody{ctx: ctx, left: 31, started: true, ReadCloser: io.NopCloser(resourceReader(func(p []byte) (int, error) {
		calls++
		cancel()
		return 1, nil
	}))}
	if n, err := b.Read(make([]byte, 11)); n != 1 || err != context.Canceled || calls != 1 {
		t.Fatal("read beyond cancellation")
	}
}

type staticRecorder struct {
	*httptest.ResponseRecorder
	writes []int
}

func (w *staticRecorder) Write(buf []byte) (int, error) {
	w.writes = append(w.writes, len(buf))
	return w.ResponseRecorder.Write(buf)
}

func TestStaticBridgeStreamsUncertainReplies(t *testing.T) {
	for _, mode := range []string{"file", "dynamic", "sse", "spoof", "off"} {
		t.Run(mode, func(t *testing.T) {
			enabled := studyStatic && !studyPrivateReads && mode != "off" && mode != "spoof"
			backend := resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
				if r.Header.Get(staticHeader) != "" {
					t.Fatal("spoofed request marker")
				}
				raw, _ := base64.RawURLEncoding.DecodeString(r.Header.Get(contextHeader))
				var env bridgeContext
				if json.Unmarshal(raw, &env) != nil || (env.StaticRead == "probe") != enabled {
					t.Fatal("bad envelope")
				}
				resp := testStaticResponse(env.RequestID)
				resp.Request = r
				if mode == "dynamic" {
					resp.Header.Del(staticHeader)
				}
				if mode == "sse" {
					resp.Header.Set("Content-Type", "text/event-stream")
				}
				remaining := 65536
				resp.Body = io.NopCloser(resourceReader(func(p []byte) (int, error) {
					if remaining == 0 {
						resp.Trailer = http.Header{staticHeader: {env.RequestID}}
						return 0, io.EOF
					}
					n := min(remaining, 16384, len(p))
					clear(p[:n])
					remaining -= n
					return n, nil
				}))
				return resp, nil
			})
			bridge := buildProfileBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 9031, backend, "", nil, mode != "off")
			req := staticExample()
			if mode == "spoof" {
				req.Header.Set(staticHeader, "1")
			}
			w := &staticRecorder{ResponseRecorder: httptest.NewRecorder()}
			bridge.ServeHTTP(w, req)
			batched := enabled && batchStatic && mode == "file"
			if w.Code != 200 || w.Body.Len() != 65536 || w.writes[0] != 16384 || (len(w.writes) == 3) != batched ||
				(!batched && len(w.writes) != 4) {
				t.Fatalf("writes %v", w.writes)
			}
			if w.Header().Get(staticHeader) != "" || w.Header().Get(http.TrailerPrefix+staticHeader) != "" {
				t.Fatal("proof leaked")
			}
		})
	}
}

type partialStaticWriter struct {
	*httptest.ResponseRecorder
	sizes []int
}

func (w *partialStaticWriter) Write(p []byte) (int, error) {
	w.sizes = append(w.sizes, len(p))
	if len(w.sizes) == 3 {
		return len(p) - 1, nil
	}
	return w.ResponseRecorder.Write(p)
}

func TestStaticInterruptsReclaimLoan(t *testing.T) {
	if !batchStatic || studyPrivateReads {
		t.Skip("run with the isolated static batch tag")
	}
	for _, block := range []bool{false, true} {
		ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
		closed, held, done := make(chan struct{}), make(chan struct{}), make(chan struct{})
		calls := 0
		backend := resourceRoundTripper(func(r *http.Request) (*http.Response, error) {
			read := r.Context().Value(staticKey{}).(*staticRead)
			resp := testStaticResponse(read.envelope.RequestID)
			resp.Request = r
			resp.Body = trackedBody{resourceReader(func(p []byte) (int, error) {
				calls++
				if block && calls == 3 {
					close(held)
					<-r.Context().Done()
					return 0, r.Context().Err()
				}
				if calls > 4 {
					return 0, io.EOF
				}
				n := min(len(p), 16384)
				clear(p[:n])
				return n, nil
			}), closed}
			return resp, nil
		})
		bridge := buildProfileBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 9031, backend, "", nil, true)
		w := &partialStaticWriter{ResponseRecorder: httptest.NewRecorder()}
		go func() {
			defer close(done)
			bridge.ServeHTTP(w, staticExample().WithContext(ctx))
		}()
		if block {
			select {
			case <-held:
				cancel()
			case <-ctx.Done():
				t.Fatal("did not reach blocked read")
			}
		}
		select {
		case <-done:
		case <-time.After(2 * time.Second):
			cancel()
			t.Fatal("bridge did not exit")
		}
		cancel()
		select {
		case <-closed:
		default:
			t.Fatal("response leak")
		}
		if bridge.exchanges.snapshot().Active != 0 || len(bridge.buffers.idle) != 1 {
			t.Fatal("resource leak")
		}
		if !block && (calls != 4 || len(w.sizes) != 3 || w.sizes[2] != 16384) {
			t.Fatal("read past final short write")
		}
		if block && calls != 3 {
			t.Fatal("read after cancellation")
		}
	}
}
