package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"testing"
	"time"
)

func TestCandidateRoutesLocalAppHost(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Host != "test.localhost:20443" || r.URL.RequestURI() != "/api/app?limit=2" {
			http.Error(w, "unexpected request authority or path", http.StatusBadRequest)
			return
		}
		if r.Header.Get("X-Forwarded-Proto") != "http" {
			http.Error(w, "missing scheme", http.StatusBadRequest)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = io.WriteString(w, "ok")
	}))
	defer upstream.Close()
	target, err := url.Parse(upstream.URL)
	if err != nil {
		t.Fatal(err)
	}
	bridge, transport := newBridge(target)
	defer transport.CloseIdleConnections()

	request := httptest.NewRequest(http.MethodGet, "http://test.localhost:20443/api/app?limit=2", nil)
	response := httptest.NewRecorder()
	bridge.ServeHTTP(response, request)
	if response.Code != http.StatusOK || response.Body.String() != "ok" {
		t.Fatalf("unexpected bridge response: %d %s", response.Code, response.Body)
	}
}

func TestBridgeTracesManagedShortArrival(t *testing.T) {
	const managedPath = "/api/app-engine/sessions/synthetic-session/proxy/short"
	arrivals := make(chan int64, 1)
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-AE-Ingress-Trace") != "1" {
			http.Error(w, "missing fixture trace header", http.StatusBadRequest)
			return
		}
		arrivals <- time.Now().UnixNano()
		w.Header().Set("X-AE-Edge-Entered-Ns", "1")
		w.Header().Set("X-AE-Edge-Headers-Ns", "2")
		w.WriteHeader(http.StatusNoContent)
	}))
	defer upstream.Close()
	target, err := url.Parse(upstream.URL)
	if err != nil {
		t.Fatal(err)
	}
	bridge, transport := newBridge(target)
	defer transport.CloseIdleConnections()

	request := httptest.NewRequest(http.MethodGet, managedPath, nil)
	request.Header.Set("X-AE-Ingress-Trace", "1")
	response := httptest.NewRecorder()
	bridge.ServeHTTP(response, request)
	if response.Code != http.StatusNoContent {
		t.Fatalf("unexpected bridge status: %d", response.Code)
	}
	appArrival := <-arrivals
	entered := readBridgeTime(t, response.Header(), "X-AE-Edge-Entered-Ns")
	headers := readBridgeTime(t, response.Header(), "X-AE-Edge-Headers-Ns")
	if entered > appArrival || headers < appArrival {
		t.Fatalf("edge timestamps do not bracket the backend arrival: %d, %d, %d", entered, appArrival, headers)
	}
}

func readBridgeTime(t *testing.T, header http.Header, name string) int64 {
	t.Helper()
	values := header.Values(name)
	if len(values) != 1 {
		t.Fatalf("expected exactly one %s, got %v", name, values)
	}
	stamp, err := strconv.ParseInt(values[0], 10, 64)
	if err != nil || stamp == 0 {
		t.Fatalf("invalid %s: %v", name, values)
	}
	return stamp
}

func TestBridgeSkipsTraceOutsideManagedShortRoute(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	defer upstream.Close()
	target, err := url.Parse(upstream.URL)
	if err != nil {
		t.Fatal(err)
	}
	bridge, transport := newBridge(target)
	defer transport.CloseIdleConnections()

	const managedPath = "/api/app-engine/sessions/synthetic-session/proxy/short"
	tests := []struct {
		method, path, trace string
	}{
		{http.MethodGet, managedPath, ""},
		{http.MethodGet, managedPath, "0"},
		{http.MethodPost, managedPath, "1"},
		{http.MethodGet, "/unmanaged/short", "1"},
		{http.MethodGet, "/api/app-engine/sessions/synthetic-session/extra/proxy/short", "1"},
	}
	for _, test := range tests {
		request := httptest.NewRequest(test.method, test.path, nil)
		request.Header.Set("X-AE-Ingress-Trace", test.trace)
		response := httptest.NewRecorder()
		bridge.ServeHTTP(response, request)
		if response.Code != http.StatusNoContent {
			t.Fatalf("unexpected bridge status: %d", response.Code)
		}
		for _, name := range []string{"X-AE-Edge-Entered-Ns", "X-AE-Edge-Headers-Ns"} {
			if len(response.Header().Values(name)) != 0 {
				t.Fatalf("unexpected %s for %s %s with trace flag %q", name, test.method, test.path, test.trace)
			}
		}
	}
}

func TestCandidateAddressRestrictions(t *testing.T) {
	tests := []struct {
		address, labIP string
		allowed        bool
	}{
		{"192.0.2.2:20443", "192.0.2.2", true},
		{"127.0.0.1:20443", "", true},
		{"192.0.2.2:20443", "", false},
		{"0.0.0.0:20443", "0.0.0.0", false},
		{"[::]:20443", "", false},
		{"localhost:20443", "", false},
		{"127.0.0.1:0", "", false},
		{"127.0.0.1:wrong", "", false},
	}
	for _, test := range tests {
		if allowedAddress(test.address, test.labIP) != test.allowed {
			t.Errorf("wrong eligibility for %s (lab %q)", test.address, test.labIP)
		}
	}
}
