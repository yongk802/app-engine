package main

import (
	"bufio"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/http/httptrace"
	"net/textproto"
	"net/url"
	"strings"
	"testing"
)

const testGeneration = "0123456789abcdef0123456789abcdef"

func TestBootstrapRequiresIsolatedProfile(t *testing.T) {
	base := `{"version":1,"generation":"0123456789abcdef0123456789abcdef","listen":"127.0.0.1:0","udp":true,"advertise":true,"upstream":"https://127.0.0.1:42181"}`
	cfg, target, err := readConfig(bufio.NewReaderSize(strings.NewReader(base+"\n"), maxBootstrapBytes))
	if err != nil || !cfg.UDP || target.Host != "127.0.0.1:42181" {
		t.Fatalf("loopback profile did not parse: %v", err)
	}
	strict := strings.Replace(base, `"version":1`, `"version":1,"tls_profile":"hybrid-required"`, 1)
	cfg, _, err = readConfig(bufio.NewReaderSize(strings.NewReader(strict+"\n"), maxBootstrapBytes))
	if err != nil || cfg.TLSProfile != "hybrid-required" {
		t.Fatalf("hybrid-required profile did not parse: %v", err)
	}

	for _, input := range []string{
		strings.Replace(base, "127.0.0.1:0", "0.0.0.0:0", 1),
		strings.Replace(base, "\"udp\":true", "\"udp\":false", 1),
		strings.Replace(base, "42181", "0", 1),
		strings.Replace(base, "42181", "42181/path", 1),
		strings.Replace(base, "\"version\":1", "\"unknown\":1,\"version\":1", 1),
		strings.Replace(strict, "hybrid-required", "unknown", 1),
		strings.Repeat("x", maxBootstrapBytes),
	} {
		if _, _, err := readConfig(bufio.NewReaderSize(strings.NewReader(input+"\n"), maxBootstrapBytes)); err == nil {
			t.Fatal("invalid bootstrap accepted")
		}
	}
	if _, _, err := readConfig(bufio.NewReaderSize(strings.NewReader(base), maxBootstrapBytes)); err == nil {
		t.Fatal("unterminated bootstrap accepted")
	}
}

func TestBridgeOwnsTransportMetadataAndAltSvc(t *testing.T) {
	got := make(chan *http.Request, 1)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got <- r
		w.Header().Set("Alt-Svc", "h3=\":6543\"")
		w.WriteHeader(http.StatusAccepted)
	}))
	defer backend.Close()
	target, err := url.Parse(backend.URL)
	if err != nil {
		t.Fatal(err)
	}
	handler := newBridge(target, testGeneration, true, 19443, http.DefaultTransport)
	req := httptest.NewRequest("POST", "https://app.localhost:19443/path?q=yes", strings.NewReader("sample"))
	req.RemoteAddr = net.JoinHostPort("127.0.0.1", "42521")
	for _, h := range []string{"Forwarded", "X-Forwarded-For", "X-Forwarded-Anything", "X-App-Engine-MTLS-Proxy", "Early-Data", contextHeader} {
		req.Header.Set(h, "supplied by client")
	}
	req.Header.Set("Authorization", "Bearer fixture")
	result := httptest.NewRecorder()
	handler.ServeHTTP(result, req)
	if result.Code != http.StatusAccepted || result.Header().Get("Alt-Svc") != `h3=":19443"; ma=60` {
		t.Fatalf("unexpected bridge response: %d, %q", result.Code, result.Header().Get("Alt-Svc"))
	}
	upstream := <-got
	if upstream.Host != req.Host || upstream.URL.RequestURI() != req.URL.RequestURI() ||
		upstream.Header.Get("Authorization") != "Bearer fixture" {
		t.Fatal("expected authority, path, or ordinary authorization lost")
	}
	for _, h := range []string{"Forwarded", "X-Forwarded-For", "X-Forwarded-Anything", "X-App-Engine-MTLS-Proxy", "Early-Data"} {
		if upstream.Header.Get(h) != "" {
			t.Fatalf("unexpected upstream header %s", h)
		}
	}
	data, err := base64.RawURLEncoding.DecodeString(upstream.Header.Get(contextHeader))
	if err != nil {
		t.Fatal(err)
	}
	var envelope bridgeContext
	if err := json.Unmarshal(data, &envelope); err != nil {
		t.Fatal(err)
	}
	if envelope.Generation != testGeneration || envelope.Version != "1.0" ||
		envelope.Scheme != "https" || envelope.Authority != req.Host ||
		envelope.ClientIP != "127.0.0.1" || !isHex128(envelope.RequestID) {
		t.Fatal("bridge context did not reflect trusted facts")
	}
	handler = newBridge(target, testGeneration, false, 19443, http.DefaultTransport)
	result = httptest.NewRecorder()
	handler.ServeHTTP(result, req)
	if result.Header().Get("Alt-Svc") != "" {
		t.Fatal("backend advertisement leaked with advertisement disabled")
	}
}

func TestEdgeDiscardsUpstreamAltSvcOnHintsAndTrailers(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Alt-Svc", `h3=":6543"`)
		w.Header().Set("Link", "</asset>; rel=preload")
		w.WriteHeader(http.StatusEarlyHints)
		w.Header().Del("Link")
		w.Header().Del("Alt-Svc")
		w.Header().Set("Trailer", "Alt-Svc, X-Lab-Test")
		w.WriteHeader(http.StatusOK)
		io.WriteString(w, "response")
		w.Header().Set("Alt-Svc", `h3=":6543"`)
		w.Header().Set("X-Lab-Test", "preserved")
	}))
	defer backend.Close()
	target, err := url.Parse(backend.URL)
	if err != nil {
		t.Fatal(err)
	}
	edge := httptest.NewServer(newBridge(target, testGeneration, false, 19443, http.DefaultTransport))
	defer edge.Close()
	req, err := http.NewRequestWithContext(t.Context(), http.MethodGet, edge.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	hint := httptrace.ClientTrace{Got1xxResponse: func(code int, header textproto.MIMEHeader) error {
		if code != http.StatusEarlyHints || header.Get("Link") == "" || header.Get("Alt-Svc") != "" {
			t.Errorf("unexpected interim headers: %d %+v", code, header)
		}
		return nil
	}}
	resp, err := edge.Client().Do(req.WithContext(httptrace.WithClientTrace(req.Context(), &hint)))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if _, err := io.Copy(io.Discard, resp.Body); err != nil {
		t.Fatal(err)
	}
	if resp.Header.Get("Alt-Svc") != "" || resp.Trailer.Get("Alt-Svc") != "" ||
		resp.Trailer.Get("X-Lab-Test") != "preserved" {
		t.Fatalf("unexpected upstream headers or trailers: %v %v", resp.Header, resp.Trailer)
	}
}
