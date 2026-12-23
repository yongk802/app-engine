package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"

	"github.com/quic-go/quic-go/http3"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (roundTrip roundTripFunc) RoundTrip(request *http.Request) (*http.Response, error) {
	return roundTrip(request)
}

func TestBridgeKeepsAuthorityAndMarksVerifiedHTTP3(t *testing.T) {
	target, _ := url.Parse("https://127.0.0.1:8443")
	p := &pool{}
	bridge := newBridge(target, []*pool{p}, []http.RoundTripper{roundTripFunc(func(request *http.Request) (*http.Response, error) {
		if request.Host != "fixture.localhost:8443" || request.URL.Host != target.Host {
			t.Fatalf("authority or target mismatch: %q / %q", request.Host, request.URL.Host)
		}
		if request.URL.RequestURI() != "/api/engine?a=b" || request.Header.Get(poolHeader) != "" || request.Header.Get("Authorization") != "Bearer fixture" {
			t.Fatal("proxy metadata did not stay local or request metadata was lost")
		}
		return &http.Response{
			StatusCode: 200, Proto: "HTTP/3", ProtoMajor: 3, Header: make(http.Header),
			Body: io.NopCloser(strings.NewReader("ok")), ContentLength: 2,
			TLS: &tls.ConnectionState{NegotiatedProtocol: "h3", VerifiedChains: [][]*x509.Certificate{{}}},
		}, nil
	})})
	r := httptest.NewRequest(http.MethodGet, "http://fixture.localhost:8443/api/engine?a=b", nil)
	r.Header.Set(poolHeader, "0")
	r.Header.Set("Authorization", "Bearer fixture")
	w := httptest.NewRecorder()
	bridge.ServeHTTP(w, r)
	if w.Code != 200 || w.Header().Get(protocolHeader) != "HTTP/3" || w.Body.String() != "ok" {
		t.Fatalf("unexpected response: %d %v %q", w.Code, w.Header(), w.Body.String())
	}
	w = httptest.NewRecorder()
	bridge.ServeHTTP(w, httptest.NewRequest(http.MethodGet, statsPath, nil))
	var stats poolStats
	if err := json.Unmarshal(w.Body.Bytes(), &stats); err != nil || len(stats.Pools) != 1 || stats.Pools[0].Completed != 1 || stats.Pools[0].Active != 0 {
		t.Fatalf("unexpected local stats: %d %s", w.Code, w.Body.String())
	}
}

func TestBridgeRejectsMissingPoolAndUnverifiedResponse(t *testing.T) {
	target, _ := url.Parse("https://127.0.0.1:8443")
	p := &pool{}
	bridge := newBridge(target, []*pool{p}, []http.RoundTripper{roundTripFunc(func(*http.Request) (*http.Response, error) {
		return &http.Response{
			StatusCode: 200, ProtoMajor: 3, Header: http.Header{protocolHeader: {"HTTP/3"}},
			Body: io.NopCloser(strings.NewReader("ok")),
		}, nil
	})})
	for _, tc := range []struct {
		poolID string
		status int
	}{{"", 400}, {"4", 400}, {"0", 502}} {
		request := httptest.NewRequest(http.MethodGet, "/api/engine", nil)
		request.Header.Set(poolHeader, tc.poolID)
		w := httptest.NewRecorder()
		bridge.ServeHTTP(w, request)
		if w.Code != tc.status || w.Header().Get(protocolHeader) != "" {
			t.Fatalf("pool %q: got status %d and headers %v", tc.poolID, w.Code, w.Header())
		}
	}
}

func TestOneVerifiedQUICConnectionForDistinctRequests(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	fixture := httptest.NewTLSServer(http.NotFoundHandler())
	defer fixture.Close()
	roots := x509.NewCertPool()
	roots.AddCert(fixture.Certificate())
	udp, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer udp.Close()
	target, _ := url.Parse("https://" + udp.LocalAddr().String())
	h3 := &http3.Server{
		TLSConfig: http3.ConfigureTLSConfig(fixture.TLS),
		Handler: http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
			if request.Host != "fixture.localhost:8443" || request.ProtoMajor != 3 {
				http.Error(writer, "incorrect fixture authority or version", 400)
				return
			}
			io.WriteString(writer, "ok")
		}),
	}
	defer h3.Close()
	go h3.Serve(udp)
	counter := &pool{}
	transport := makeTransport(target, counter, roots)
	defer transport.Close()
	client := httptest.NewServer(newBridge(target, []*pool{counter}, []http.RoundTripper{transport}))
	defer client.Close()

	for range 4 {
		request, err := http.NewRequestWithContext(ctx, http.MethodGet, client.URL+"/api/engine", nil)
		if err != nil {
			t.Fatal(err)
		}
		request.Host = "fixture.localhost:8443"
		request.Header.Set(poolHeader, "0")
		response, err := client.Client().Do(request)
		if err != nil {
			t.Fatal(err)
		}
		body, err := io.ReadAll(response.Body)
		response.Body.Close()
		if err != nil || response.StatusCode != 200 || response.Header.Get(protocolHeader) != "HTTP/3" || string(body) != "ok" {
			t.Fatalf("unexpected response status %d, body %q, err %v", response.StatusCode, body, err)
		}
	}
	row := snapshot([]*pool{counter}).Pools[0]
	if row.Dials != 1 || row.DialAttempts != 1 || row.LastALPN != "h3" {
		t.Fatalf("expected one verified QUIC connection, got %+v", row)
	}
}
