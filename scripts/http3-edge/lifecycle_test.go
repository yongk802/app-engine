package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"log"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

func tlsFixture(t *testing.T, clientAuth tls.ClientAuthType, backendStatus int, groups ...tls.CurveID) (config, *url.URL, *tls.Config) {
	t.Helper()
	return tlsFixtureWithHandler(t, clientAuth, backendStatus, nil, groups...)
}

func tlsFixtureWithHandler(t *testing.T, clientAuth tls.ClientAuthType, backendStatus int, handler http.Handler, groups ...tls.CurveID) (config, *url.URL, *tls.Config) {
	t.Helper()
	return tlsRouteFixture(t, clientAuth, backendStatus, handler, false, groups...)
}

func tlsRouteFixture(t *testing.T, clientAuth tls.ClientAuthType, backendStatus int, handler http.Handler, includeEngine bool, groups ...tls.CurveID) (config, *url.URL, *tls.Config) {
	t.Helper()
	pub, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	client := &x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: "isolated lab client fixture"},
		NotBefore:    now.Add(-time.Minute),
		NotAfter:     now.Add(time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth},
	}
	clientDER, err := x509.CreateCertificate(rand.Reader, client, client, pub, key)
	if err != nil {
		t.Fatal(err)
	}
	clientPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: clientDER})
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(clientPEM) {
		t.Fatal("could not trust isolated client fixture")
	}
	backend := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get(contextHeader) == "" || r.TLS.Version != tls.VersionTLS13 {
			http.Error(w, "unexpected backhaul", http.StatusBadRequest)
			return
		}
		if handler != nil && (includeEngine || r.URL.Path != "/api/engine") {
			handler.ServeHTTP(w, r)
			return
		}
		response := "verified bridge"
		if r.URL.Path == "/migration-fixture" {
			if r.Header.Get("Authorization") != "Bearer migration-fixture" {
				http.Error(w, "fixture bearer required", http.StatusUnauthorized)
				return
			}
			response = "authorized migration fixture"
		}
		w.WriteHeader(backendStatus)
		fmt.Fprint(w, response)
	}))
	backend.Config.ErrorLog = log.New(io.Discard, "", 0)
	backend.TLS = &tls.Config{
		MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
		ClientAuth: clientAuth, ClientCAs: pool, SessionTicketsDisabled: true, CurvePreferences: groups,
	}
	backend.StartTLS()
	t.Cleanup(backend.Close)
	target, err := url.Parse(backend.URL)
	if err != nil {
		t.Fatal(err)
	}
	backendPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: backend.Certificate().Raw})
	edgeTrust := x509.NewCertPool()
	edgeTrust.AddCert(backend.Certificate())
	pemKey := func(value any) string {
		data, err := x509.MarshalPKCS8PrivateKey(value)
		if err != nil {
			t.Fatal(err)
		}
		return string(pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: data}))
	}
	return config{
		Version: 1, Generation: testGeneration, Listen: "127.0.0.1:0", UDP: true, Advertise: true,
		ServerCA: string(backendPEM), ClientCert: string(clientPEM), ClientKey: pemKey(key),
		EdgeCert: string(backendPEM), EdgeKey: pemKey(backend.TLS.Certificates[0].PrivateKey),
	}, target, &tls.Config{RootCAs: edgeTrust, MinVersion: tls.VersionTLS13}
}

func TestEdgeVerifiedProtocolsAndBoundedDrain(t *testing.T) {
	for _, profile := range []string{"", "hybrid-required"} {
		t.Run("tls-"+profile, func(t *testing.T) {
			verifyProtocolsAndDrain(t, profile)
		})
	}
}

func verifyProtocolsAndDrain(t *testing.T, profile string) {
	cfg, target, trust := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK)
	cfg.TLSProfile = profile
	group := tls.X25519
	if profile == "hybrid-required" {
		group = tls.X25519MLKEM768
	}
	trust.CurvePreferences = []tls.CurveID{group}

	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	in, out := io.Pipe()
	defer in.Close()
	defer out.Close()
	done := make(chan error, 1)
	go func() {
		err := run(ctx, cfg, target, out)
		// Preserve the startup failure if readiness was never written.
		_ = out.CloseWithError(err)
		done <- err
	}()
	var ready readyMessage
	if err := json.NewDecoder(in).Decode(&ready); err != nil {
		t.Fatal(err)
	}
	if ready.State != "ready" || ready.Generation != cfg.Generation || !ready.UDP || ready.Port == 0 || ready.TLSProfile != profile {
		t.Fatalf("unexpected readiness: %+v", ready)
	}

	address := net.JoinHostPort(loopback, fmt.Sprint(ready.Port))
	tcp := func(h2 bool, group tls.CurveID) *http.Transport {
		protocols := new(http.Protocols)
		protocols.SetHTTP1(!h2)
		protocols.SetHTTP2(h2)
		settings := trust.Clone()
		settings.CurvePreferences = []tls.CurveID{group}
		if !h2 {
			settings.NextProtos = []string{"http/1.1"}
		}
		return &http.Transport{Protocols: protocols, TLSClientConfig: settings}
	}
	h1, h2 := tcp(false, group), tcp(true, group)
	defer h1.CloseIdleConnections()
	defer h2.CloseIdleConnections()
	positive := new(rejectionCount)
	h3 := positive.client(t, address, trust.Clone())
	defer h3.Close()
	for _, trial := range []struct {
		name      string
		alpn      string
		transport http.RoundTripper
	}{
		{"HTTP/1.1", "http/1.1", h1}, {"HTTP/2.0", "h2", h2}, {"HTTP/3.0", "h3", h3},
	} {
		t.Run(trial.name, func(t *testing.T) {
			client := &http.Client{Transport: trial.transport, Timeout: 3 * time.Second}
			resp, err := client.Get("https://" + address + "/api/engine")
			if err != nil {
				if trial.transport == h3 {
					positive.failure(t, "H3 request failed", err)
				}
				t.Fatal(err)
			}
			defer resp.Body.Close()
			if trial.transport == h3 && !positive.verifiedSocket() {
				t.Fatal("unverified local H3 socket")
			}
			data, err := io.ReadAll(resp.Body)
			if err != nil || resp.StatusCode != http.StatusOK || string(data) != "verified bridge" ||
				resp.Proto != trial.name || resp.TLS.NegotiatedProtocol != trial.alpn ||
				resp.TLS.Version != tls.VersionTLS13 || resp.TLS.CurveID != group || !strings.Contains(resp.Header.Get("Alt-Svc"), "ma=60") {
				t.Fatalf("protocol, TLS or body verification failed for %s", trial.name)
			}
		})
	}

	if profile == "hybrid-required" {
		legacyH1, legacyH2 := tcp(false, tls.X25519), tcp(true, tls.X25519)
		defer legacyH1.CloseIdleConnections()
		defer legacyH2.CloseIdleConnections()
		legacyTLS := trust.Clone()
		legacyTLS.CurvePreferences = []tls.CurveID{tls.X25519}
		count := new(rejectionCount)
		legacyH3 := count.client(t, address, legacyTLS)
		defer legacyH3.Close()
		for _, transport := range []http.RoundTripper{legacyH1, legacyH2, legacyH3} {
			client := http.Client{Transport: transport, Timeout: 3 * time.Second}
			resp, err := client.Get("https://" + address + "/api/engine")
			if err == nil {
				resp.Body.Close()
				t.Fatalf("%T accepted an X25519-only client under the hybrid-required profile", transport)
			}
			if transport == legacyH3 && !count.refused(err) {
				count.failure(t, "missing remote handshake refusal", err)
			}
			if errors.Is(err, context.DeadlineExceeded) {
				t.Fatalf("%T timed out instead of refusing an X25519-only client", transport)
			}
		}
	}

	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("edge did not drain")
	}
	listener, err := net.Listen("tcp4", address)
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	packet, err := net.ListenPacket("udp4", address)
	if err != nil {
		t.Fatal(err)
	}
	defer packet.Close()
}

func TestEdgeReadinessRequiresMutualTLS(t *testing.T) {
	cfg, target, _ := tlsFixture(t, tls.NoClientCert, http.StatusOK)
	var output strings.Builder
	err := run(t.Context(), cfg, target, &output)
	if err == nil || output.Len() > 0 {
		t.Fatal("edge sent readiness for a backhaul that did not request an edge certificate")
	}
}

func TestEdgeReadinessRequiresTrustedClientCertificate(t *testing.T) {
	cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK)
	other, _, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK)
	cfg.ClientCert, cfg.ClientKey = other.ClientCert, other.ClientKey
	var output strings.Builder
	err := run(t.Context(), cfg, target, &output)
	if err == nil || output.Len() > 0 {
		t.Fatal("edge sent readiness using an untrusted client certificate")
	}
}

func TestEdgeReadinessRequiresApplicationAcceptance(t *testing.T) {
	cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusForbidden)
	var output strings.Builder
	err := run(t.Context(), cfg, target, &output)
	if err == nil || output.Len() > 0 {
		t.Fatal("edge sent readiness although the application rejected the probe")
	}
}

func TestEdgeReadinessRejectsClassicalOnlyBackhaul(t *testing.T) {
	cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK, tls.X25519)
	cfg.TLSProfile = "hybrid-required"
	ctx, cancel := context.WithTimeout(t.Context(), time.Second)
	defer cancel()
	var output strings.Builder
	err := run(ctx, cfg, target, &output)
	if err == nil || output.Len() != 0 {
		t.Fatal("hybrid-required edge became ready with an X25519-only backhaul")
	}
}
