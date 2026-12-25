package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync"
	"testing"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

func TestHybridEdgeKeepsAuthorizedRequestAfterLoopbackPathChange(t *testing.T) {
	cfg, target, trust := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK, tls.X25519MLKEM768)
	cfg.TLSProfile = hybridRequired
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	in, out := io.Pipe()
	done := make(chan error, 1)
	go func() {
		defer out.Close()
		done <- run(ctx, cfg, target, out)
	}()
	defer func() {
		cancel()
		in.Close()
		select {
		case err := <-done:
			if err != nil {
				t.Errorf("edge shutdown: %v", err)
			}
		case <-time.After(5 * time.Second):
			t.Error("edge did not drain")
		}
	}()

	var ready readyMessage
	stopRead := context.AfterFunc(ctx, func() { in.CloseWithError(ctx.Err()) })
	err := json.NewDecoder(in).Decode(&ready)
	stopRead()
	if err != nil {
		t.Fatal(err)
	}
	addr, err := net.ResolveUDPAddr("udp4", fmt.Sprintf("127.0.0.1:%d", ready.Port))
	if err != nil {
		t.Fatal(err)
	}
	newTransport := func() *quic.Transport {
		t.Helper()
		packet, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { packet.Close() })
		transport := &quic.Transport{Conn: packet}
		t.Cleanup(func() { transport.Close() })
		return transport
	}
	first, next := newTransport(), newTransport()
	trust.NextProtos = []string{"h3"}
	trust.CurvePreferences = []tls.CurveID{tls.X25519MLKEM768}
	conn, err := first.Dial(ctx, addr, trust, &quic.Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.CloseWithError(0, "")
	client := (&http3.Transport{}).NewClientConn(conn)

	request := func() {
		t.Helper()
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, "https://"+addr.String()+"/migration-fixture", nil)
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Authorization", "Bearer migration-fixture")
		resp, err := client.RoundTrip(req)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		body, err := io.ReadAll(resp.Body)
		if err != nil || resp.StatusCode != http.StatusOK || string(body) != "authorized migration fixture" ||
			resp.TLS == nil || resp.TLS.CurveID != tls.X25519MLKEM768 {
			t.Fatalf("unexpected authorized H3 response: %d (%v)", resp.StatusCode, err)
		}
	}

	request()
	if conn.LocalAddr().String() != first.Conn.LocalAddr().String() {
		t.Fatal("connection did not start on the first loopback port")
	}
	nextPath, err := conn.AddPath(next)
	if err != nil {
		t.Fatal(err)
	}
	if err := nextPath.Probe(ctx); err != nil {
		t.Fatal(err)
	}
	if err := nextPath.Switch(); err != nil {
		t.Fatal(err)
	}
	request()
	// The first request drives the connection loop. Wait for the queued path
	// change to apply before sending the request that checks continuity.
	ticker := time.NewTicker(time.Millisecond)
	defer ticker.Stop()
	for conn.LocalAddr().String() != next.Conn.LocalAddr().String() {
		select {
		case <-ticker.C:
		case <-ctx.Done():
			t.Fatal("connection did not move to the second loopback port")
		}
	}
	request()
}

type heldFixtureBackend struct {
	started chan<- struct{}
	release <-chan struct{}
}

func (b heldFixtureBackend) RoundTrip(request *http.Request) (*http.Response, error) {
	b.started <- struct{}{}
	select {
	case <-b.release:
		return &http.Response{StatusCode: http.StatusNoContent, Body: http.NoBody}, nil
	case <-request.Context().Done():
		return nil, request.Context().Err()
	}
}

func TestBridgeRefusesAtAdmissionLimitAndRecovers(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	started := make(chan struct{}, maxExchanges+1)
	release := make(chan struct{})
	releaseHeld := sync.OnceFunc(func() { close(release) })
	defer releaseHeld()
	finished := make(chan int, maxExchanges)
	bridge := newBridge(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, testGeneration, false, 0,
		heldFixtureBackend{started: started, release: release})

	request := func() int {
		req := httptest.NewRequestWithContext(ctx, http.MethodGet, "https://localhost/api/engine", nil)
		req.RemoteAddr = "127.0.0.1:12345"
		response := httptest.NewRecorder()
		bridge.ServeHTTP(response, req)
		return response.Code
	}
	for range maxExchanges {
		go func() { finished <- request() }()
	}
	for range maxExchanges {
		select {
		case <-started:
		case <-ctx.Done():
			t.Fatal("admitted fixture requests did not reach the backend")
		}
	}
	requestWithinDeadline := func() int {
		result := make(chan int, 1)
		go func() { result <- request() }()
		select {
		case status := <-result:
			return status
		case <-ctx.Done():
			t.Fatal("fixture request missed the admission deadline")
			return 0
		}
	}
	if status := requestWithinDeadline(); status != http.StatusServiceUnavailable {
		t.Fatalf("full admission returned %d, want 503", status)
	}
	select {
	case <-started:
		t.Fatal("refused fixture request reached the backend")
	default:
	}

	releaseHeld()
	for range maxExchanges {
		select {
		case status := <-finished:
			if status != http.StatusNoContent {
				t.Fatalf("admitted fixture request returned %d", status)
			}
		case <-ctx.Done():
			t.Fatal("admitted fixture requests did not drain")
		}
	}
	if status := requestWithinDeadline(); status != http.StatusNoContent {
		t.Fatalf("recovered admission returned %d, want 204", status)
	}
}
