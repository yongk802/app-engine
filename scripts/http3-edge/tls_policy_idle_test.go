//go:build policyqualification

package main

import (
	"context"
	"errors"
	"io"
	"net/http"
	"testing"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

// Keep ordinary test runs fast. This opt-in check spends a full real idle
// interval with transport pings, so only the server's HTTP idle timer wins.
func TestHybridPolicyIdleReclaimsConnection(t *testing.T) {
	ctx, addr, trust := policyEdge(t, nil, 40*time.Second)
	open := func() *quic.Conn {
		t.Helper()
		conn := policyDial(t, ctx, addr, trust, 5*time.Second)
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, "https://"+addr.String()+"/api/engine", nil)
		if err != nil {
			t.Fatal(err)
		}
		resp, err := (&http3.Transport{}).NewClientConn(conn).RoundTrip(req)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		response, err := io.ReadAll(io.LimitReader(resp.Body, 64))
		if err != nil || resp.StatusCode != 200 || string(response) != "verified bridge" {
			t.Fatal("unexpected idle fixture response")
		}
		return conn
	}
	conn := open()
	start := time.Now()
	select {
	case <-ctx.Done():
		t.Fatal("HTTP idle deadline missed")
	case <-conn.Context().Done():
	}
	elapsed := time.Since(start)
	var remote *quic.ApplicationError
	if !errors.As(context.Cause(conn.Context()), &remote) || !remote.Remote ||
		remote.ErrorCode != quic.ApplicationErrorCode(http3.ErrCodeNoError) || remote.ErrorMessage != "idle timeout" ||
		elapsed < 29*time.Second || elapsed > 35*time.Second {
		t.Fatalf("expected remote HTTP idle closure, got %T after %v", context.Cause(conn.Context()), elapsed)
	}
	open()
	t.Logf("idle: remote=h3_no_error elapsed_ms=%d reconnect=200", elapsed.Milliseconds())
}
