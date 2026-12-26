package main

import (
	"context"
	"encoding/binary"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func creditRoot(t *testing.T) string {
	t.Helper()
	root, err := os.MkdirTemp("/tmp", "flow-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := os.Remove(root); err != nil {
			t.Error(err)
		}
	})
	return root
}

func TestCreditReservationIncludesIngressCopiesPrivateAndEgress(t *testing.T) {
	if connectionReceiveBytes*maxFrontendConnections+2*proxyChunkBytes*maxExchanges+
		maxExchanges*(2*32<<10+96<<10) <= maxAdapterPayloadBytes {
		t.Fatal("control must expose the original overcommit")
	}
	limits := budgetFor("private")
	if limits.chunk != 16<<10 || limits.stream != 64<<10 || limits.connection != 128<<10 ||
		limits.private != 32<<10 || limits.headroom != 96<<10 {
		t.Fatalf("bad credit plan: %+v", limits)
	}
	reserved := limits.perExchange()
	if reserved+limits.stream != maxStreamPayloadBytes ||
		maxFrontendConnections*limits.connection+maxExchanges*reserved != maxAdapterPayloadBytes {
		t.Fatalf("incorrect charge: %+v", limits)
	}
	control := budgetFor("")
	if control.stream != 128<<10 || control.connection != 384<<10 ||
		control.chunk != 32<<10 || control.perExchange() != 64<<10 {
		t.Fatal("off-path rollback changed")
	}
}

func TestCreditPreReadStallsAndCancellationWakesUpload(t *testing.T) {
	root := creditRoot(t)
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	stats := &creditCounters{}
	exchange, err := openCredit(ctx, root, stats)
	if err != nil {
		t.Fatal(err)
	}
	defer exchange.close()
	peer, err := net.Dial("unix", filepath.Join(root, exchange.name))
	if err != nil {
		t.Fatal(err)
	}
	defer peer.Close()
	var reads atomic.Int32
	body := exchange.upload(io.NopCloser(resourceReader(func(p []byte) (int, error) {
		reads.Add(1)
		return len(p), nil
	})))
	p := make([]byte, 256<<10)
	for range 2 {
		if n, err := body.Read(p); n != 16<<10 || err != nil {
			t.Fatalf("read %d, %v", n, err)
		}
	}
	done := make(chan error, 1)
	readNext := func() { _, err := body.Read(p); done <- err }
	go readNext()
	select {
	case err := <-done:
		t.Fatalf("premature read: %v", err)
	case <-time.After(30 * time.Millisecond):
	}
	if reads.Load() != 2 {
		t.Fatal("read ahead of receiver credit")
	}
	if err := binary.Write(peer, binary.BigEndian, uint64(16<<10)); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		if err != nil || reads.Load() != 3 {
			t.Fatalf("did not resume: %v", err)
		}
	case <-time.After(time.Second):
		t.Fatal("credit did not unblock one read")
	}
	go readNext()
	cancel()
	select {
	case err := <-done:
		if err == nil || reads.Load() != 3 {
			t.Fatal("read beyond cancellation")
		}
	case <-time.After(time.Second):
		t.Fatal("blocked credit read outlived context")
	}
	exchange.close()
	if stats.active.Load() != 0 || stats.opened.Load() != 1 {
		t.Fatal("credit ownership leaked")
	}
}

func TestCreditRejectsOutOfOrderAndDuplicateAcknowledgements(t *testing.T) {
	for _, value := range []uint64{0, 1, 2 << 14, ^uint64(0)} {
		root := creditRoot(t)
		x, err := openCredit(t.Context(), root, &creditCounters{})
		if err != nil {
			t.Fatal(err)
		}
		peer, err := net.Dial("unix", filepath.Join(root, x.name))
		if err != nil {
			t.Fatal(err)
		}
		if err := binary.Write(peer, binary.BigEndian, value); err != nil {
			t.Fatal(err)
		}
		body := x.upload(io.NopCloser(strings.NewReader(strings.Repeat("x", 40<<10))))
		got, err := io.Copy(io.Discard, body)
		if err == nil || got != 32<<10 {
			t.Fatalf("credit %d allowed %d, %v", value, got, err)
		}
		peer.Close()
		x.close()
	}
}

func TestCreditBridgeOwnsControlHeaderAndAccountsDownload(t *testing.T) {
	root := creditRoot(t)
	stats := &creditCounters{}
	target, _ := url.Parse("https://127.0.0.1:1")
	ack := make(chan uint64, 1)
	backend := resourceRoundTripper(func(req *http.Request) (*http.Response, error) {
		name := req.Header.Get(creditHeader)
		if !isHex128(name) || name == strings.Repeat("a", 32) {
			t.Fatal("caller influenced credit name")
		}
		peer, err := net.Dial("unix", filepath.Join(root, name))
		if err != nil {
			t.Fatal(err)
		}
		go func() {
			defer peer.Close()
			var count uint64
			_ = binary.Read(peer, binary.BigEndian, &count)
			ack <- count
		}()
		header := http.Header{}
		header.Set(creditHeader, "1")
		return &http.Response{StatusCode: 200, Request: req, Header: header,
			Body: io.NopCloser(strings.NewReader(strings.Repeat("z", 17<<10)))}, nil
	})
	bridge := buildBridge(target, testGeneration, false, 0, backend, root, stats)
	req := httptest.NewRequest("GET", "https://localhost/api/app-engine/sessions/lease/proxy/events", nil)
	req.RemoteAddr = "127.0.0.1:443"
	req.Header.Set(creditHeader, strings.Repeat("a", 32))
	w := httptest.NewRecorder()
	bridge.ServeHTTP(w, req)
	if w.Code != 200 || w.Header().Get(creditHeader) != "" || w.Body.Len() != 17<<10 {
		t.Fatal("private header leaked or response corrupted")
	}
	select {
	case n := <-ack:
		if n != 16<<10 {
			t.Fatalf("incorrect ack %d", n)
		}
	case <-time.After(time.Second):
		t.Fatal("no ack")
	}
	if stats.active.Load() != 0 || bridge.exchanges.active.Load() != 0 {
		t.Fatal("exchange leak")
	}
}

func TestCreditAdmissionAtAggregateCapacity(t *testing.T) {
	root := creditRoot(t)
	target, _ := url.Parse("https://127.0.0.1:1")
	bridge := buildBridge(target, testGeneration, false, 0, http.DefaultTransport, root, &creditCounters{})
	for range 64 {
		if !bridge.exchanges.acquire() {
			t.Fatal("refused within aggregate limit")
		}
	}
	req := httptest.NewRequest("GET", "https://localhost/api/app-engine/sessions/lease/proxy/events", nil)
	req.RemoteAddr = "127.0.0.1:443"
	w := httptest.NewRecorder()
	bridge.ServeHTTP(w, req)
	if w.Code != http.StatusServiceUnavailable {
		t.Fatal("overload admitted")
	}
	for range 64 {
		bridge.exchanges.release()
	}
	if !bridge.exchanges.acquire() {
		t.Fatal("capacity was not recovered")
	}
	bridge.exchanges.release()
}

// net/http can close an upload before the request context is cancelled.
// A pending private acknowledgement must honor Body.Close independently.
func TestCreditBodyCloseCancelsWaitAndPreservesResponseDirection(t *testing.T) {
	for _, connected := range []bool{false, true} {
		root := creditRoot(t)
		x, err := openCredit(t.Context(), root, &creditCounters{})
		if err != nil {
			t.Fatal(err)
		}
		defer x.close()
		body := x.upload(io.NopCloser(strings.NewReader(strings.Repeat("u", 48<<10))))
		if _, err := io.CopyN(io.Discard, body, 32<<10); err != nil {
			t.Fatal(err)
		}
		dial := func() net.Conn {
			peer, err := net.Dial("unix", filepath.Join(root, x.name))
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { peer.Close() })
			return peer
		}
		var peer net.Conn
		if connected {
			peer = dial()
		}
		done := make(chan error, 1)
		go func() { _, err := body.Read(make([]byte, 1)); done <- err }()
		deadline := time.Now().Add(time.Second)
		for x.stats.uploadWaits.Load() == 0 && time.Now().Before(deadline) {
			time.Sleep(time.Millisecond)
		}
		if x.stats.uploadWaits.Load() != 1 {
			t.Fatal("did not enter window wait")
		}
		if err := body.Close(); err != nil {
			t.Fatal(err)
		}
		select {
		case err := <-done:
			if err == nil {
				t.Fatal("closed body returned payload")
			}
		case <-time.After(400 * time.Millisecond):
			t.Fatalf("body close left credit read blocked, connected=%t", connected)
		}
		if !connected {
			peer = dial()
		}
		download := &creditDownload{ReadCloser: io.NopCloser(strings.NewReader(strings.Repeat("d", creditQuantum))), exchange: x}
		if n, err := download.Read(make([]byte, creditQuantum)); n != creditQuantum || err != nil {
			t.Fatalf("early close broke response, n=%d err=%v", n, err)
		}
		var count uint64
		peer.SetReadDeadline(time.Now().Add(time.Second))
		if err := binary.Read(peer, binary.BigEndian, &count); err != nil || count != creditQuantum {
			t.Fatalf("missing response acknowledgement: %d, %v", count, err)
		}
		x.close()
	}
}

func TestCreditReleaseFinishesAcceptBeforeRecyclingSlot(t *testing.T) {
	for _, start := range []bool{false, true} {
		root := creditRoot(t)
		x, err := openCredit(t.Context(), root, &creditCounters{})
		if err != nil {
			t.Fatal(err)
		}
		if start {
			stopped := make(chan struct{})
			close(stopped)
			if _, err := x.accept(stopped); err == nil {
				t.Fatal("expected stopped upload")
			}
		}
		x.close()
		select {
		case <-x.ready:
			if x.peer != nil || x.acceptErr == nil {
				t.Fatal("released channel still accepts grants")
			}
		default:
			t.Fatal("pending accept can outlive its reservation")
		}
	}
}
