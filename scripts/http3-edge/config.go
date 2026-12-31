package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

const (
	loopback          = "127.0.0.1"
	maxBootstrapBytes = 64 * 1024
	hybridRequired    = "hybrid-required"
)

type config struct {
	Diagnostics bool `json:"diagnostics,omitempty"`
	StaticLab   bool `json:"static_lab,omitempty"`

	CreditDir  string `json:"credit_directory,omitempty"`
	Version    int    `json:"version"`
	Generation string `json:"generation"`
	Listen     string `json:"listen"`
	UDP        bool   `json:"udp"`
	UDPOnly    bool   `json:"udp_only,omitempty"`
	Advertise  bool   `json:"advertise"`
	TLSProfile string `json:"tls_profile,omitempty"`
	Upstream   string `json:"upstream"`
	ServerCA   string `json:"server_ca_pem"`
	ClientCert string `json:"client_cert_pem"`
	ClientKey  string `json:"client_key_pem"`
	EdgeCert   string `json:"edge_cert_pem"`
	EdgeKey    string `json:"edge_key_pem"`
}

func isHex128(value string) bool {
	if len(value) != 32 {
		return false
	}
	for _, char := range value {
		if !(char >= '0' && char <= '9') && !(char >= 'a' && char <= 'f') {
			return false
		}
	}
	return true
}

func loopbackAddress(address string, allowZero bool) bool {
	host, rawPort, err := net.SplitHostPort(address)
	if err != nil || host != loopback {
		return false
	}
	port, err := strconv.ParseUint(rawPort, 10, 16)
	return err == nil && (port != 0 || allowZero) && rawPort == strconv.FormatUint(port, 10)
}

func (cfg config) validListener() bool {
	if !cfg.UDPOnly {
		return loopbackAddress(cfg.Listen, true)
	}
	// A separate TCP owner selects the exact loopback authority.
	addr, err := netip.ParseAddrPort(cfg.Listen)
	return err == nil && addr.Addr().String() == loopback && addr.String() == cfg.Listen &&
		addr.Port() >= 1024 && cfg.UDP && !cfg.Advertise && cfg.TLSProfile == hybridRequired &&
		!cfg.StaticLab && cfg.CreditDir == ""
}

// A struct decode folds key case, accepts null for a bool and loses duplicate
// keys. Check the original frame so ambiguity cannot switch TCP ownership.
func validUDPOnlyOption(frame []byte) bool {
	decoder := json.NewDecoder(bytes.NewReader(frame))
	if start, err := decoder.Token(); err != nil || start != json.Delim('{') {
		return false
	}
	seen := false
	var value json.RawMessage
	for decoder.More() {
		token, err := decoder.Token()
		key, ok := token.(string)
		end := decoder.InputOffset()
		if err != nil || !ok || decoder.Decode(&value) != nil {
			return false
		}
		if !strings.EqualFold(key, "udp_only") {
			continue
		}
		if seen || !bytes.HasSuffix(frame[:end], []byte(`"udp_only"`)) ||
			(string(value) != "true" && string(value) != "false") {
			return false
		}
		seen = true
	}
	return true
}

func isolatedCreditDirectory(directory string) bool {
	if runtime.GOOS != "linux" || !filepath.IsAbs(directory) {
		return false
	}
	canonical, err := filepath.EvalSymlinks(directory)
	if err != nil || canonical != directory {
		return false
	}
	info, err := os.Lstat(directory)
	if err != nil || !info.IsDir() || info.Mode().Perm() != 0700 {
		return false
	}
	interfaces, err := net.Interfaces()
	return err == nil && len(interfaces) == 1 && interfaces[0].Flags&net.FlagLoopback != 0
}

func readConfig(source *bufio.Reader) (config, *url.URL, error) {
	var cfg config
	line, err := source.ReadSlice('\n')
	if err != nil || len(line) > maxBootstrapBytes {
		return cfg, nil, errors.New("invalid bootstrap frame")
	}
	decoder := json.NewDecoder(bytes.NewReader(line))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&cfg); err != nil || decoder.Decode(&struct{}{}) != io.EOF || !validUDPOnlyOption(line) {
		return cfg, nil, errors.New("invalid bootstrap configuration")
	}
	if cfg.Version != 1 || !isHex128(cfg.Generation) || !cfg.validListener() ||
		(cfg.Advertise && !cfg.UDP) || (cfg.TLSProfile != "" && cfg.TLSProfile != hybridRequired) {
		return cfg, nil, errors.New("invalid lab profile")
	}
	if cfg.CreditDir != "" && (cfg.TLSProfile != hybridRequired || !isolatedCreditDirectory(cfg.CreditDir)) {
		return cfg, nil, errors.New("invalid private credit profile")
	}
	if cfg.StaticLab && (!studyStatic || studyPrivateReads || cfg.CreditDir != "" || cfg.TLSProfile != hybridRequired) {
		return cfg, nil, errors.New("invalid static delivery profile")
	}
	target, err := url.Parse(cfg.Upstream)
	if err != nil || target == nil || cfg.Upstream != "https://"+target.Host ||
		!loopbackAddress(target.Host, false) {
		return cfg, nil, errors.New("invalid upstream endpoint")
	}
	return cfg, target, nil
}

func (cfg config) tlsConfig(cert tls.Certificate) *tls.Config {
	policy := &tls.Config{
		MinVersion:             tls.VersionTLS13,
		MaxVersion:             tls.VersionTLS13,
		SessionTicketsDisabled: true,
		Certificates:           []tls.Certificate{cert},
	}
	if cfg.TLSProfile == hybridRequired {
		policy.CurvePreferences = []tls.CurveID{tls.X25519MLKEM768}
		policy.VerifyConnection = func(state tls.ConnectionState) error {
			if state.CurveID != tls.X25519MLKEM768 {
				return errors.New("TLS connection did not negotiate X25519MLKEM768")
			}
			return nil
		}
	}
	return policy
}

func upstreamTLS(cfg config) (*tls.Config, error) {
	cert, err := tls.X509KeyPair([]byte(cfg.ClientCert), []byte(cfg.ClientKey))
	if err != nil {
		return nil, errors.New("invalid upstream client credentials")
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM([]byte(cfg.ServerCA)) {
		return nil, errors.New("invalid upstream trust anchor")
	}
	client := cfg.tlsConfig(cert)
	client.RootCAs = roots
	client.ServerName = loopback
	return client, nil
}

func probeUpstream(ctx context.Context, target *url.URL, client *tls.Config, generation, authority string) error {
	probe := client.Clone()
	requested := false
	probe.GetClientCertificate = func(info *tls.CertificateRequestInfo) (*tls.Certificate, error) {
		requested = true
		cert := &probe.Certificates[0]
		if err := info.SupportsCertificate(cert); err != nil {
			return nil, err
		}
		return cert, nil
	}
	raw, err := dialBackhaul(ctx, &net.Dialer{}, target.Host)
	if err != nil {
		return errors.New("upstream private connection failed")
	}
	conn := tls.Client(raw, probe)
	defer conn.Close()
	if err := conn.HandshakeContext(ctx); err != nil {
		return errors.New("upstream mTLS handshake failed")
	}
	if !requested {
		return errors.New("upstream did not request a client certificate")
	}
	// The client can finish a TLS 1.3 handshake before it sees the server
	// accept or reject its certificate. Require a response to a read-only
	// request to confirm both sides can use the private HTTP channel.
	deadline, _ := ctx.Deadline()
	if err := conn.SetDeadline(deadline); err != nil {
		return errors.New("upstream readiness deadline unavailable")
	}
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, target.String()+"/api/engine", nil)
	if err != nil {
		return errors.New("upstream readiness request unavailable")
	}
	req.Close = true
	req.Host = authority
	req.Header.Set(contextHeader, encodeBridgeContext(generation, authority, loopback, nil))
	if err := req.Write(conn); err != nil {
		return errors.New("upstream mTLS readiness failed")
	}
	resp, err := http.ReadResponse(bufio.NewReader(conn), req)
	if err != nil {
		return errors.New("upstream mTLS readiness failed")
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return errors.New("upstream readiness response invalid")
	}
	return nil
}

// requestID is an opaque, fresh exchange correlation value.
func requestID() string {
	var id [16]byte
	rand.Read(id[:])
	return hex.EncodeToString(id[:])
}
