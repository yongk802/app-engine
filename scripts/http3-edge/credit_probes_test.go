package main

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestCreditObserverSeparatesEngineRefusalFromFailedPrivateHop(t *testing.T) {
	root := creditRoot(t)
	target, _ := url.Parse("https://127.0.0.1:1")
	stats := &creditCounters{}
	for _, failure := range []error{nil, io.EOF, context.Canceled, errors.New("never log sensitive data")} {
		backend := resourceRoundTripper(func(req *http.Request) (*http.Response, error) {
			if failure != nil {
				return nil, failure
			}
			return &http.Response{StatusCode: 502, Header: http.Header{}, Request: req, Body: io.NopCloser(strings.NewReader("engine refused"))}, nil
		})
		handler := buildBridge(target, testGeneration, false, 0, backend, root, stats)
		req := httptest.NewRequest("GET", "https://localhost/api/app-engine/sessions/x/proxy/short", nil)
		req.RemoteAddr = "127.0.0.1:443"
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, req)
		if w.Code != 502 {
			t.Fatalf("response changed %d", w.Code)
		}
	}
	snapshot := stats.snapshot(budgetFor(root))
	for _, k := range []string{"engine_502", "backhaul_eof", "backhaul_cancel", "backhaul_other"} {
		if snapshot[k] != uint64(1) {
			t.Errorf("missing %s in %v", k, snapshot)
		}
	}
}
