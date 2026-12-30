package main

import (
	"context"
	"crypto/tls"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"sync/atomic"
	"testing"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
	"github.com/quic-go/quic-go/qlog"
	"github.com/quic-go/quic-go/qlogwriter"
)

func policyEdge(t *testing.T, app http.Handler, deadline time.Duration) (context.Context, *net.UDPAddr, *tls.Config) {
	t.Helper()
	cfg, target, trust := tlsFixtureWithHandler(t, tls.RequireAndVerifyClientCert, http.StatusOK,
		app, tls.X25519MLKEM768)
	cfg.TLSProfile = hybridRequired
	ctx, cancel := context.WithTimeout(t.Context(), deadline)
	input, output := io.Pipe()
	done := make(chan error, 1)
	go func() {
		defer output.Close()
		done <- run(ctx, cfg, target, output)
	}()
	t.Cleanup(func() {
		cancel()
		input.Close()
		select {
		case err := <-done:
			if err != nil {
				t.Errorf("edge shutdown: %v", err)
			}
		case <-time.After(5 * time.Second):
			t.Error("edge did not drain")
		}
	})
	stop := context.AfterFunc(ctx, func() { input.CloseWithError(ctx.Err()) })
	defer stop()
	var ready readyMessage
	if err := json.NewDecoder(input).Decode(&ready); err != nil {
		t.Fatal(err)
	}
	trust.NextProtos = []string{"h3"}
	trust.CurvePreferences = []tls.CurveID{tls.X25519MLKEM768}
	return ctx, &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: ready.Port}, trust
}

func policyTransport(t *testing.T) *quic.Transport {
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

func TestPolicyTLSSettingsOnBothHops(t *testing.T) {
	cfg, _, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK)
	for _, profile := range []string{"", hybridRequired} {
		cfg.TLSProfile = profile
		private, err := upstreamTLS(cfg)
		if err != nil || private.InsecureSkipVerify || private.RootCAs == nil || private.ServerName != loopback {
			t.Fatal("unverified private TLS configuration")
		}
		for _, settings := range []*tls.Config{cfg.tlsConfig(tls.Certificate{}), private} {
			if settings.MinVersion != tls.VersionTLS13 || settings.MaxVersion != tls.VersionTLS13 ||
				!settings.SessionTicketsDisabled || settings.ClientSessionCache != nil {
				t.Fatal("unexpected TLS version or ticket policy")
			}
			if profile == hybridRequired && (len(settings.CurvePreferences) != 1 ||
				settings.CurvePreferences[0] != tls.X25519MLKEM768 || settings.VerifyConnection == nil ||
				settings.VerifyConnection(tls.ConnectionState{CurveID: tls.X25519}) == nil) {
				t.Fatal("hybrid-required profile accepted a classical group")
			}
		}
	}
}

// Count only successfully received Retry packets. Never serialize qlog data.
type retryCounter struct{ retries atomic.Int32 }

func (r *retryCounter) AddProducer() qlogwriter.Recorder { return r }
func (r *retryCounter) Close() error                     { return nil }
func (r *retryCounter) RecordEvent(event qlogwriter.Event) {
	if packet, ok := event.(qlog.PacketReceived); ok && packet.Header.PacketType == qlog.PacketTypeRetry {
		r.retries.Add(1)
	}
}

type ticketCounter struct {
	tls.ClientSessionCache
	issued atomic.Int32
}

func (s *ticketCounter) Put(key string, session *tls.ClientSessionState) {
	if session != nil {
		s.issued.Add(1)
	}
	s.ClientSessionCache.Put(key, session)
}

func policyDial(t *testing.T, ctx context.Context, addr *net.UDPAddr, trust *tls.Config, keepalive time.Duration) *quic.Conn {
	t.Helper()
	trace := new(retryCounter)
	conn, err := policyTransport(t).Dial(ctx, addr, trust, &quic.Config{
		MaxIdleTimeout:  time.Minute,
		KeepAlivePeriod: keepalive,
		Tracer:          func(context.Context, bool, quic.ConnectionID) qlogwriter.Trace { return trace },
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { conn.CloseWithError(0, "") })
	state := conn.ConnectionState()
	if !state.TLS.HandshakeComplete || state.TLS.Version != tls.VersionTLS13 || state.TLS.NegotiatedProtocol != "h3" ||
		state.TLS.CurveID != tls.X25519MLKEM768 || len(state.TLS.VerifiedChains) == 0 || state.TLS.DidResume ||
		state.Used0RTT || trace.retries.Load() != 1 {
		t.Fatal("missing fully verified fresh hybrid H3 handshake with one Retry")
	}
	return conn
}

// The synthetic app owns scope. It intentionally has no deduplication so a
// duplicate effect cannot hide behind an idempotency key.
func TestHybridPolicyScopeAcrossMigrationAndReconnect(t *testing.T) {
	var revoked atomic.Bool
	var calls, effects, denied atomic.Int32
	app := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		var envelope bridgeContext
		data, err := base64.RawURLEncoding.DecodeString(r.Header.Get(contextHeader))
		if err != nil || json.Unmarshal(data, &envelope) != nil || envelope.Generation != testGeneration ||
			envelope.Version != "1.0" || !isHex128(envelope.RequestID) || envelope.Scheme != "https" ||
			envelope.Authority != r.Host || !loopbackAddress(r.Host, false) || envelope.ClientIP != loopback ||
			r.TLS.CurveID != tls.X25519MLKEM768 || len(r.TLS.VerifiedChains) == 0 || r.TLS.DidResume ||
			r.Header.Get("Early-Data") != "" || r.URL.Path != "/scope" {
			t.Error("unexpected private transport or request scope")
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		valid := "Bearer synthetic-before"
		if revoked.Load() {
			valid = "Bearer synthetic-after"
		}
		if r.Header.Get("Authorization") != valid {
			denied.Add(1)
			w.WriteHeader(http.StatusForbidden)
			return
		}
		if r.Method == http.MethodPost {
			effects.Add(1)
		}
		w.WriteHeader(http.StatusNoContent)
	})

	ctx, addr, trust := policyEdge(t, app, 8*time.Second)
	cache := &ticketCounter{ClientSessionCache: tls.NewLRUClientSessionCache(2)}
	trust.ClientSessionCache = cache
	conn := policyDial(t, ctx, addr, trust, 0)
	client := (&http3.Transport{}).NewClientConn(conn)
	request := func(method, scope string, want int) {
		t.Helper()
		req, err := http.NewRequestWithContext(ctx, method, "https://"+addr.String()+"/scope", nil)
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Authorization", "Bearer synthetic-"+scope)
		resp, err := client.RoundTrip(req)
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != want || resp.ProtoMajor != 3 {
			t.Fatalf("unexpected scope result over HTTP/%d: %d", resp.ProtoMajor, resp.StatusCode)
		}
	}

	request("POST", "before", 204)
	if effects.Load() != 1 {
		t.Fatal("one authorized POST after QUIC Retry must produce one effect")
	}
	next := policyTransport(t)
	if conn.LocalAddr().String() == next.Conn.LocalAddr().String() {
		t.Fatal("migration requires a new port")
	}
	path, err := conn.AddPath(next)
	if err != nil {
		t.Fatal(err)
	}
	if err := path.Probe(ctx); err != nil {
		t.Fatal(err)
	}
	if err := path.Switch(); err != nil {
		t.Fatal(err)
	}
	request("GET", "before", 204) // drive the queued path switch
	ticker := time.NewTicker(time.Millisecond)
	defer ticker.Stop()
	for conn.LocalAddr().String() != next.Conn.LocalAddr().String() {
		select {
		case <-ticker.C:
		case <-ctx.Done():
			t.Fatal("client never switched paths")
		}
	}
	request("GET", "before", 204)
	request("POST", "after", 403)
	revoked.Store(true)
	request("POST", "before", 403)
	request("GET", "after", 204)
	if err := conn.CloseWithError(0, ""); err != nil {
		t.Fatal(err)
	}

	conn = policyDial(t, ctx, addr, trust, 0)
	client = (&http3.Transport{}).NewClientConn(conn)
	request("POST", "before", 403)
	request("GET", "after", 204)
	if cache.issued.Load() != 0 || effects.Load() != 1 || denied.Load() != 3 || calls.Load() != 8 {
		t.Fatalf("tickets=%d effects=%d denials=%d requests=%d", cache.issued.Load(), effects.Load(), denied.Load(), calls.Load())
	}
	t.Logf("scope: tickets=%d requests=%d denials=%d effects=%d",
		cache.issued.Load(), calls.Load(), denied.Load(), effects.Load())
}
