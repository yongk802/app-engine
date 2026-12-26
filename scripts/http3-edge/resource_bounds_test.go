package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
	"golang.org/x/net/http2"
)

type resourceRoundTripper func(*http.Request) (*http.Response, error)

func (roundTrip resourceRoundTripper) RoundTrip(request *http.Request) (*http.Response, error) {
	return roundTrip(request)
}

func TestBridgeFrozenExchangeEnvelope(t *testing.T) {
	if maxExchanges != 64 || maxFrontendConnections != 32 || maxRequestStreams != 16 {
		t.Fatalf("unexpected envelope (connections=%d streams=%d exchanges=%d)",
			maxFrontendConnections, maxRequestStreams, maxExchanges)
	}
	if maximum := streamReceiveBytes + 2*proxyChunkBytes; maximum > maxStreamPayloadBytes {
		t.Fatalf("stream accounting reserves %d bytes, exceeds %d", maximum, maxStreamPayloadBytes)
	}
}

func TestBridgeBoundsReadsOnBothDirections(t *testing.T) {
	requestRead := 0
	responseRead := 0
	requestPayload := strings.Repeat("u", 256<<10)
	responsePayload := strings.Repeat("d", 256<<10)
	backend := resourceRoundTripper(func(request *http.Request) (*http.Response, error) {
		chunk := make([]byte, 256<<10)
		n, err := request.Body.Read(chunk)
		if err != nil {
			return nil, err
		}
		requestRead = n
		remaining, err := io.ReadAll(request.Body)
		if err != nil || string(chunk[:n])+string(remaining) != requestPayload {
			t.Errorf("backend did not receive the entire upload: %v", err)
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(
			resourceReader(func(p []byte) (int, error) {
				responseRead = max(responseRead, len(p))
				n := copy(p, responsePayload)
				responsePayload = responsePayload[n:]
				if n == 0 {
					return 0, io.EOF
				}
				return n, nil
			}),
		)}, nil
	})
	bridge := newBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 0, backend)
	request := httptest.NewRequest(http.MethodPost, "https://localhost/upload", strings.NewReader(requestPayload))
	request.RemoteAddr = "127.0.0.1:12345"
	response := httptest.NewRecorder()
	bridge.ServeHTTP(response, request)
	if response.Code != 200 || response.Body.String() != strings.Repeat("d", 256<<10) {
		t.Fatalf("unexpected response %d with %d bytes", response.Code, response.Body.Len())
	}
	if requestRead > 32<<10 || responseRead > 32<<10 {
		t.Fatalf("read sizes upload=%d download=%d, want at most 32 KiB each", requestRead, responseRead)
	}
}

type resourceReader func([]byte) (int, error)

func (read resourceReader) Read(p []byte) (int, error) { return read(p) }

type sleepingResponse struct {
	*httptest.ResponseRecorder
	entered chan<- struct{}
	context context.Context
}

func (w sleepingResponse) Write([]byte) (int, error) {
	close(w.entered)
	<-w.context.Done()
	return 0, w.context.Err()
}

type trackedBody struct {
	io.Reader
	closed chan<- struct{}
}

func (b trackedBody) Close() error { close(b.closed); return nil }

func TestBridgeSlowConsumerStopsProducerUntilCancellation(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	writing := make(chan struct{})
	closed := make(chan struct{})
	reads := make(chan struct{}, 2)
	backend := resourceRoundTripper(func(_ *http.Request) (*http.Response, error) {
		body := trackedBody{Reader: resourceReader(func(p []byte) (int, error) {
			select {
			case reads <- struct{}{}:
			default:
			}
			return len(p), nil
		}), closed: closed}
		return &http.Response{StatusCode: 200, Body: body}, nil
	})
	bridge := newBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 0, backend)
	request := httptest.NewRequestWithContext(ctx, http.MethodGet, "https://localhost/download", nil)
	request.RemoteAddr = "127.0.0.1:12345"
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		bridge.ServeHTTP(sleepingResponse{httptest.NewRecorder(), writing, ctx}, request)
	}()
	select {
	case <-writing:
	case <-ctx.Done():
		t.Fatal("no downstream write")
	}
	<-reads
	select {
	case <-reads:
		t.Fatal("producer read ahead while downstream was blocked")
	default:
	}
	cancel()
	select {
	case <-finished:
		select {
		case <-closed:
		default:
			t.Fatal("upstream body leaked after cancellation")
		}
	case <-time.After(time.Second):
		t.Fatal("bridge did not release the exchange after cancellation")
	}
}

func startResourceFixture(t *testing.T, handler http.Handler) (string, *tls.Config, func()) {
	t.Helper()
	cfg, target, trust := tlsFixtureWithHandler(t, tls.RequireAndVerifyClientCert, http.StatusOK, handler)
	ctx, cancel := context.WithCancel(t.Context())
	input, output := io.Pipe()
	done := make(chan error, 1)
	go func() {
		defer output.Close()
		done <- run(ctx, cfg, target, output)
	}()
	shutdown := sync.OnceFunc(func() {
		cancel()
		_ = input.Close()
		select {
		case err := <-done:
			if err != nil {
				t.Error(err)
			}
		case <-time.After(5 * time.Second):
			t.Error("resource fixture did not shut down")
		}
	})
	t.Cleanup(shutdown)
	var ready readyMessage
	stop := context.AfterFunc(ctx, func() { _ = input.CloseWithError(ctx.Err()) })
	defer stop()
	if err := json.NewDecoder(input).Decode(&ready); err != nil {
		t.Fatal(err)
	}
	return net.JoinHostPort(loopback, fmt.Sprint(ready.Port)), trust, shutdown
}

func TestWireResourceStreamEnvelope(t *testing.T) {
	address, trust, _ := startResourceFixture(t, nil)
	ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
	defer cancel()

	h2 := trust.Clone()
	h2.NextProtos = []string{"h2"}
	tcp, err := (&tls.Dialer{Config: h2}).DialContext(ctx, "tcp4", address)
	if err != nil {
		t.Fatal(err)
	}
	defer tcp.Close()
	if err := tcp.SetDeadline(time.Now().Add(3 * time.Second)); err != nil {
		t.Fatal(err)
	}
	framer := http2.NewFramer(tcp, tcp)
	if _, err := io.WriteString(tcp, http2.ClientPreface); err != nil {
		t.Fatal(err)
	}
	if err := framer.WriteSettings(); err != nil {
		t.Fatal(err)
	}
	settings := map[http2.SettingID]uint32{}
	var window uint32
	for len(settings) == 0 || window == 0 {
		frame, err := framer.ReadFrame()
		if err != nil {
			t.Fatal(err)
		}
		switch frame := frame.(type) {
		case *http2.SettingsFrame:
			if err := frame.ForeachSetting(func(s http2.Setting) error {
				settings[s.ID] = s.Val
				return nil
			}); err != nil {
				t.Fatal(err)
			}
		case *http2.WindowUpdateFrame:
			if frame.StreamID == 0 {
				window = frame.Increment
			}
		}
	}
	if settings[http2.SettingMaxConcurrentStreams] != 16 ||
		settings[http2.SettingInitialWindowSize] != 128<<10 || window+65535 != 384<<10 {
		t.Fatalf("unexpected H2 settings: %v, connection increment=%d", settings, window)
	}

	h3 := trust.Clone()
	h3.NextProtos = []string{"h3"}
	quicConn, err := quic.DialAddr(ctx, address, h3, &quic.Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer quicConn.CloseWithError(0, "")
	for range 16 {
		if _, err := quicConn.OpenStreamSync(ctx); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := quicConn.OpenStream(); err == nil {
		t.Fatal("QUIC granted a 17th request stream on one connection")
	}
	t.Logf("H2 streams=%d, stream window=%d, connection window=%d. QUIC granted 16 request streams.",
		settings[http2.SettingMaxConcurrentStreams], settings[http2.SettingInitialWindowSize], window+65535)
}

func TestWireConnectionEnvelopeSharedAcrossTCPAndQUIC(t *testing.T) {
	address, trust, _ := startResourceFixture(t, nil)
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	h2 := trust.Clone()
	h2.NextProtos = []string{"h2"}
	h3 := trust.Clone()
	h3.NextProtos = []string{"h3"}
	openTCP := func(ctx context.Context) (net.Conn, error) {
		return (&tls.Dialer{Config: h2}).DialContext(ctx, "tcp4", address)
	}
	openQUIC := func(ctx context.Context) (*quic.Conn, error) {
		return quic.DialAddr(ctx, address, h3, &quic.Config{})
	}
	var tcpHeld []net.Conn
	var quicHeld []*quic.Conn
	defer func() {
		for _, conn := range tcpHeld {
			_ = conn.Close()
		}
		for _, conn := range quicHeld {
			_ = conn.CloseWithError(0, "")
		}
	}()
	for range 16 {
		conn, err := openTCP(ctx)
		if err != nil {
			t.Fatal(err)
		}
		tcpHeld = append(tcpHeld, conn)
	}
	for range 16 {
		conn, err := openQUIC(ctx)
		if err != nil {
			t.Fatal(err)
		}
		quicHeld = append(quicHeld, conn)
	}
	if conn, err := openTCP(ctx); err == nil {
		_ = conn.Close()
		t.Fatal("shared saturation admitted another TCP connection")
	}
	if conn, err := openQUIC(ctx); err == nil {
		_ = conn.CloseWithError(0, "")
		t.Fatal("shared saturation admitted another QUIC connection")
	} else if errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("QUIC did not promptly refuse a connection: %v", err)
	}

	// Free one QUIC slot, then prove a fresh H2 connection can succeed.
	_ = quicHeld[0].CloseWithError(0, "")
	deadline, stop := context.WithTimeout(ctx, time.Second)
	defer stop()
	ticker := time.NewTicker(10 * time.Millisecond)
	defer ticker.Stop()
	for {
		cross, err := openTCP(deadline)
		if err == nil {
			_ = cross.Close()
			break
		}
		select {
		case <-ticker.C:
		case <-deadline.Done():
			t.Fatalf("released QUIC slot did not allow TCP: %v", err)
		}
	}
	t.Log("32 mixed connections held; excess TCP and QUIC refused; closing QUIC allowed TCP")
}

func TestWireShutdownReclaimsActiveStreams(t *testing.T) {
	ended := make(chan struct{}, 2)
	addr, trust, shutdown := startResourceFixture(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer func() { ended <- struct{}{} }()
		_, _ = io.WriteString(w, "open\n")
		w.(http.Flusher).Flush()
		<-r.Context().Done()
	}))
	h2 := &http.Transport{TLSClientConfig: trust.Clone(), ForceAttemptHTTP2: true}
	defer h2.CloseIdleConnections()
	h3 := &http3.Transport{TLSClientConfig: trust.Clone()}
	defer h3.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	for i, transport := range []http.RoundTripper{h2, h3} {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, "https://"+addr+"/open-stream", nil)
		if err != nil {
			t.Fatal(err)
		}
		response, err := transport.RoundTrip(req)
		if err != nil {
			t.Fatal(err)
		}
		defer response.Body.Close()
		body := make([]byte, 5)
		if _, err := io.ReadFull(response.Body, body); err != nil || response.ProtoMajor != i+2 || string(body) != "open\n" {
			t.Fatalf("unexpected held stream: %s %v", response.Proto, err)
		}
	}
	started := time.Now()
	shutdown()
	for range 2 {
		select {
		case <-ended:
		case <-ctx.Done():
			t.Fatal("shutdown left an upstream stream active")
		}
	}
	t.Logf("active H2 and H3 streams and their backhauls reclaimed in %s", time.Since(started).Round(time.Millisecond))
}
