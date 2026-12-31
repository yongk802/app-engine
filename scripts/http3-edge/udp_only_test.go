package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

const udpOnlyFrame = `{"version":1,"generation":"0123456789abcdef0123456789abcdef","listen":"127.0.0.1:1024","udp":true,"udp_only":true,"advertise":false,"tls_profile":"hybrid-required","upstream":"https://127.0.0.1:42181"}`

func TestUDPOnlyBootstrap(t *testing.T) {
	paired := strings.Replace(udpOnlyFrame, `"udp_only":true,`, "", 1)
	for _, tc := range []struct {
		name, frame string
		enabled     bool
	}{
		{"minimum", udpOnlyFrame, true},
		{"maximum", strings.Replace(udpOnlyFrame, ":1024", ":65535", 1), true},
		{"omitted", paired, false},
		{"legacy-paired", strings.Replace(paired, `"udp":true`, `"UDP":true,"diagnostics":null`, 1), false},
		{"disabled", strings.Replace(udpOnlyFrame, `"udp_only":true`, `"udp_only":false`, 1), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cfg, _, err := readConfig(bufio.NewReader(strings.NewReader(tc.frame + "\n")))
			if err != nil {
				t.Fatal(err)
			}
			data, err := json.Marshal(cfg)
			if err != nil || cfg.UDPOnly != tc.enabled || bytes.Contains(data, []byte(`"udp_only"`)) != tc.enabled {
				t.Fatal("UDP-only mode must be explicit and omitted when disabled")
			}
		})
	}
}

func TestUDPOnlyRejectsAmbiguousOption(t *testing.T) {
	for _, tc := range []struct{ name, option string }{
		{"null", `"udp_only":null`},
		{"duplicate", `"udp_only":true,"udp_only":false`},
		{"repeated-false", `"udp_only":false,"udp_only":false`},
		{"case-alias", `"Udp_Only":true`},
		{"alias-disables", `"udp_only":true,"UDP_ONLY":false`},
		{"alias-first", `"UDP_ONLY":false,"udp_only":true`},
		{"escaped-key", `"\u0075dp_only":false`},
		{"escaped-duplicate", `"udp_only":true,"udp_\u006fnly":false`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			frame := strings.Replace(udpOnlyFrame, `"udp_only":true`, tc.option, 1)
			if _, _, err := readConfig(bufio.NewReader(strings.NewReader(frame + "\n"))); err == nil {
				t.Fatal("ambiguous UDP-only option accepted")
			}
		})
	}
}

func TestUDPOnlyRejectsUnsafeProfiles(t *testing.T) {
	for _, tc := range []struct{ name, old, replacement string }{
		{"wrong-type", `"udp_only":true`, `"udp_only":"true"`},
		{"no-udp", `"udp":true`, `"udp":false`},
		{"advertising", `"advertise":false`, `"advertise":true`},
		{"missing-profile", `"tls_profile":"hybrid-required",`, ""},
		{"static", `"version":1`, `"version":1,"static_lab":true`},
		{"credits", `"version":1`, `"version":1,"credit_directory":"unused"`},
		{"zero", ":1024", ":0"},
		{"privileged", ":1024", ":1023"},
		{"overflow", ":1024", ":65536"},
		{"noncanonical", ":1024", ":01024"},
		{"wildcard", "127.0.0.1", "0.0.0.0"},
		{"hostname", "127.0.0.1", "localhost"},
		{"alias", "127.0.0.1", "127.0.0.2"},
		{"brackets", "127.0.0.1", "[127.0.0.1]"},
		{"ipv6", "127.0.0.1", "[::1]"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			frame := strings.Replace(udpOnlyFrame, tc.old, tc.replacement, 1)
			if _, _, err := readConfig(bufio.NewReader(strings.NewReader(frame + "\n"))); err == nil {
				t.Fatal("invalid UDP-only profile accepted")
			}
		})
	}
}

// Reserve a conflict-free port for the independent TCP owner and release
// the candidate UDP socket only when the test needs a free UDP port.
func reserveOwnerPort(t *testing.T) (*net.TCPListener, net.PacketConn) {
	t.Helper()
	tcp, udp, err := bindFrontend(loopback+":0", true, net.ListenPacket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		tcp.Close()
		udp.Close()
	})
	return tcp.(*net.TCPListener), udp
}

func checkTCPOwner(t *testing.T, owner *net.TCPListener) {
	t.Helper()
	client, err := net.DialTimeout("tcp4", owner.Addr().String(), time.Second)
	if err != nil {
		t.Fatal("independent TCP owner unavailable")
	}
	defer client.Close()
	if err := owner.SetDeadline(time.Now().Add(time.Second)); err != nil {
		t.Fatal(err)
	}
	peer, err := owner.Accept()
	if err != nil {
		t.Fatal("independent TCP listener lost control")
	}
	defer peer.Close()
	if peer.RemoteAddr().String() != client.LocalAddr().String() {
		t.Fatal("unexpected connection on the owner's TCP listener")
	}
}

func checkUDPOnlyRollback(t *testing.T, owner *net.TCPListener) {
	t.Helper()
	checkTCPOwner(t, owner)
	packet, err := net.ListenPacket("udp4", owner.Addr().String())
	if err != nil {
		t.Fatal("UDP socket still held on rollback")
	}
	packet.Close()
}

func expectStartupRefusal(t *testing.T, cfg config, target *url.URL, want string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	var ready bytes.Buffer
	err := runWithReports(ctx, cfg, target, &ready, io.Discard)
	if err == nil || err.Error() != want || ready.Len() != 0 {
		t.Fatalf("expected %q without readiness, got %v", want, err)
	}
}

func TestUDPOnlyBusyPortPreservesPairedDefault(t *testing.T) {
	owner, packet := reserveOwnerPort(t)
	cfg, target, _ := tlsFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK, tls.X25519MLKEM768)
	cfg.Listen, cfg.TLSProfile, cfg.Advertise = owner.Addr().String(), hybridRequired, false
	expectStartupRefusal(t, cfg, target, "TCP listener unavailable")
	cfg.UDPOnly = true
	expectStartupRefusal(t, cfg, target, "UDP listener unavailable")
	packet.Close()
	checkUDPOnlyRollback(t, owner)
}

func TestUDPOnlyReadinessRefusal(t *testing.T) {
	for _, tc := range []struct {
		name, failure string
		auth          tls.ClientAuthType
		group         tls.CurveID
		status        int
	}{
		{"no-mtls", "upstream did not request a client certificate", tls.NoClientCert, tls.X25519MLKEM768, 200},
		{"classical", "upstream mTLS handshake failed", tls.RequireAndVerifyClientCert, tls.X25519, 200},
		{"rejected", "upstream readiness response invalid", tls.RequireAndVerifyClientCert, tls.X25519MLKEM768, 403},
	} {
		t.Run(tc.name, func(t *testing.T) {
			owner, packet := reserveOwnerPort(t)
			packet.Close()
			cfg, target, _ := tlsFixture(t, tc.auth, tc.status, tc.group)
			cfg.Listen, cfg.TLSProfile = owner.Addr().String(), hybridRequired
			cfg.Advertise, cfg.UDPOnly = false, true
			expectStartupRefusal(t, cfg, target, tc.failure)
			checkUDPOnlyRollback(t, owner)
		})
	}
}

func TestUDPOnlyServesH3BesideIndependentTCP(t *testing.T) {
	owner, packet := reserveOwnerPort(t)
	packet.Close()
	address := owner.Addr().String()
	var probes atomic.Int32
	app := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.Host != address || r.TLS.CurveID != tls.X25519MLKEM768 ||
			len(r.TLS.VerifiedChains) == 0 {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		if r.URL.RequestURI() == "/api/engine" {
			probes.Add(1)
			w.WriteHeader(http.StatusOK)
			return
		}
		w.Header().Set("Alt-Svc", `h3=":6543"`)
		io.WriteString(w, "verified bridge")
	})
	cfg, target, trust := tlsRouteFixture(t, tls.RequireAndVerifyClientCert, http.StatusOK, app, true, tls.X25519MLKEM768)
	cfg.Listen, cfg.TLSProfile = address, hybridRequired
	cfg.Advertise, cfg.UDPOnly, cfg.Diagnostics = false, true, true
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	in, out := io.Pipe()
	var logs bytes.Buffer
	done := make(chan error, 1)
	go func() {
		err := runWithReports(ctx, cfg, target, out, &logs)
		out.CloseWithError(err)
		done <- err
	}()
	drain := sync.OnceFunc(func() {
		cancel()
		in.Close()
		select {
		case err := <-done:
			if err != nil {
				t.Error(err)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("UDP-only listener did not drain")
		}
	})
	defer drain()
	stop := context.AfterFunc(ctx, func() { in.CloseWithError(ctx.Err()) })
	defer stop()
	var ready readyMessage
	if err := json.NewDecoder(in).Decode(&ready); err != nil {
		t.Fatal(err)
	}
	want := readyMessage{Version: 1, Generation: cfg.Generation, State: "ready", Port: owner.Addr().(*net.TCPAddr).Port,
		UDP: true, TLSProfile: hybridRequired}
	if ready != want || probes.Load() != 1 {
		t.Fatal("expected exactly one authenticated readiness probe for the owner's authority")
	}
	checkTCPOwner(t, owner)
	trust.CurvePreferences = []tls.CurveID{tls.X25519MLKEM768}
	h3 := localH3(t, address, trust)
	defer h3.Close()
	client := &http.Client{Transport: h3, Timeout: 3 * time.Second}
	resp, err := client.Get("https://" + address + "/probe")
	if err != nil {
		t.Fatal(err)
	}
	data, err := io.ReadAll(resp.Body)
	resp.Body.Close()
	if err != nil || resp.StatusCode != http.StatusOK || string(data) != "verified bridge" ||
		resp.ProtoMajor != 3 || resp.TLS.NegotiatedProtocol != "h3" || resp.TLS.CurveID != tls.X25519MLKEM768 ||
		resp.Header.Get("Alt-Svc") != "" {
		t.Fatal("expected verified HTTP/3 without advertisement")
	}
	drain()
	checkUDPOnlyRollback(t, owner)
	resources, diagnostics, _ := strings.Cut(logs.String(), "\n")
	report := parseDiagnostics(t, diagnostics)
	if !strings.HasPrefix(resources, "app-engine edge resources ") || report.Protocols["h3"] != 1 || report.Completed != 1 ||
		report.Pressure.Connections.Peak != 1 || report.Pressure.Exchanges.Peak != 1 || report.Pressure.Exchanges.Active != 0 {
		t.Fatal("unexpected UDP-only resource or exchange accounting")
	}
}
