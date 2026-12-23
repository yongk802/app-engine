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

	"github.com/quic-go/quic-go/http3"
)

func tlsFixture(t *testing.T, clientAuth tls.ClientAuthType, backendStatus int) (config, *url.URL, *tls.Config) {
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
		w.WriteHeader(backendStatus)
		fmt.Fprint(w, "verified bridge")
	}))
	backend.Config.ErrorLog = log.New(io.Discard, "", 0)
	backend.TLS = &tls.Config{
		MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
		ClientAuth: clientAuth, ClientCAs: pool, SessionTicketsDisabled: true,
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
	cfg, target, trust := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK)
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	in, out := io.Pipe()
	defer in.Close()
	defer out.Close()
	done := make(chan error, 1)
	go func() {
		defer out.Close()
		done <- run(ctx, cfg, target, out)
	}()
	var ready readyMessage
	if err := json.NewDecoder(in).Decode(&ready); err != nil {
		t.Fatal(err)
	}
	if ready.State != "ready" || ready.Generation != cfg.Generation || !ready.UDP || ready.Port == 0 {
		t.Fatalf("unexpected readiness: %+v", ready)
	}

	address := net.JoinHostPort(loopback, fmt.Sprint(ready.Port))
	tcp := func(h2 bool) *http.Transport {
		protocols := new(http.Protocols)
		protocols.SetHTTP1(!h2)
		protocols.SetHTTP2(h2)
		settings := trust.Clone()
		if !h2 {
			settings.NextProtos = []string{"http/1.1"}
		}
		return &http.Transport{Protocols: protocols, TLSClientConfig: settings}
	}
	h1, h2 := tcp(false), tcp(true)
	defer h1.CloseIdleConnections()
	defer h2.CloseIdleConnections()
	h3 := &http3.Transport{TLSClientConfig: trust.Clone()}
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
				t.Fatal(err)
			}
			defer resp.Body.Close()
			data, err := io.ReadAll(resp.Body)
			if err != nil || resp.StatusCode != http.StatusOK || string(data) != "verified bridge" ||
				resp.Proto != trial.name || resp.TLS.NegotiatedProtocol != trial.alpn ||
				resp.TLS.Version != tls.VersionTLS13 || !strings.Contains(resp.Header.Get("Alt-Svc"), "ma=60") {
				t.Fatalf("unexpected protocol response: %s %v %s (%v)", resp.Proto, resp.TLS, data, err)
			}
		})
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
