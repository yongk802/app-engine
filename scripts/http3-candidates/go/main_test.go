package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"testing"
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
