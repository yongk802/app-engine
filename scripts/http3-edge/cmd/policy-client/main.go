// policy-client exercises only the synthetic loopback lab. The disposable
// public root arrives on stdin. No system trust store, DNS, or qlog output.
package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"sync"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
	"github.com/quic-go/quic-go/qlog"
	"github.com/quic-go/quic-go/qlogwriter"
)

const hostname = "play.deployment.test"

type observations struct {
	InitialBytes   int   `json:"initial_packet_bytes"`
	RetryBytes     int   `json:"retry_packet_bytes"`
	Retries        int   `json:"retries"`
	RemoteSettings int   `json:"remote_settings"`
	RetryConfirmed bool  `json:"retry_confirmed"`
	IdleMS         int64 `json:"idle_ms"`
	Streams        int64 `json:"request_streams"`
	MaxData        int64 `json:"receive_bytes"`
	StreamData     int64 `json:"request_stream_receive_bytes"`
}

// Filter events synchronously. Never copy a header, packet, token or trace.
type counter struct {
	mu     sync.Mutex
	counts observations
}

func (c *counter) AddProducer() qlogwriter.Recorder { return c }
func (c *counter) Close() error                     { return nil }
func (c *counter) snapshot() observations {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.counts
}

func (c *counter) RecordEvent(event qlogwriter.Event) {
	c.mu.Lock()
	defer c.mu.Unlock()
	switch e := event.(type) {
	case qlog.PacketSent:
		if c.counts.Retries == 0 && e.Header.PacketType == qlog.PacketTypeInitial {
			c.counts.InitialBytes += e.Raw.Length
		}
	case qlog.PacketReceived:
		if e.Header.PacketType == qlog.PacketTypeRetry {
			c.counts.Retries++
			c.counts.RetryBytes += e.Raw.Length
		}
	case qlog.ParametersSet:
		if e.Initiator == qlog.InitiatorRemote {
			c.counts.RemoteSettings++
			c.counts.RetryConfirmed = e.RetrySourceConnectionID.Valid()
			c.counts.IdleMS = e.MaxIdleTimeout.Milliseconds()
			c.counts.Streams = e.InitialMaxStreamsBidi
			c.counts.MaxData = int64(e.InitialMaxData)
			c.counts.StreamData = int64(e.InitialMaxStreamDataBidiRemote)
		}
	}
}

func probe(port int, group tls.CurveID, roots *x509.CertPool) error {
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	ip := net.IPv4(127, 0, 0, 1)
	socket, err := net.ListenUDP("udp4", &net.UDPAddr{IP: ip})
	if err != nil {
		return err
	}
	defer socket.Close()
	transport := &quic.Transport{Conn: socket}
	defer transport.Close()
	events := new(counter)
	policy := &tls.Config{
		ServerName: hostname, RootCAs: roots, NextProtos: []string{"h3"},
		MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
		CurvePreferences: []tls.CurveID{group},
	}
	conn, err := transport.Dial(ctx, &net.UDPAddr{IP: ip, Port: port}, policy, &quic.Config{
		Tracer: func(context.Context, bool, quic.ConnectionID) qlogwriter.Trace { return events },
	})
	output := json.NewEncoder(os.Stdout)
	if err != nil {
		// QUIC CRYPTO_ERROR + TLS handshake_failure. A local timeout or
		// certificate verification error is never a policy refusal.
		var remote *quic.TransportError
		if group == tls.X25519 && errors.As(err, &remote) && remote.Remote && remote.ErrorCode == 0x128 {
			return output.Encode(map[string]any{"tls_alert": "handshake_failure", "quic": events.snapshot()})
		}
		return err
	}
	defer conn.CloseWithError(0, "")
	state := conn.ConnectionState()
	s := state.TLS
	if !s.HandshakeComplete || s.DidResume || state.Used0RTT || s.Version != tls.VersionTLS13 ||
		s.NegotiatedProtocol != "h3" || s.CurveID != group || len(s.VerifiedChains) == 0 ||
		s.VerifiedChains[0][0].PublicKeyAlgorithm != x509.RSA {
		return errors.New("unexpected TLS state")
	}
	req, err := http.NewRequestWithContext(ctx, "GET",
		fmt.Sprintf("https://%s:%d/api/engine?tls-policy", hostname, port), nil)
	if err != nil {
		return err
	}
	resp, err := (&http3.Transport{}).NewClientConn(conn).RoundTrip(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	n, err := io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<20))
	if err != nil || n >= 1<<20 || resp.StatusCode != 200 || resp.ProtoMajor != 3 {
		return errors.New("invalid lab response")
	}
	return output.Encode(map[string]any{
		"tls": "TLSv1.3", "group": s.CurveID.String(), "alpn": s.NegotiatedProtocol,
		"certificate_key": "RSA", "cipher": tls.CipherSuiteName(s.CipherSuite),
		"resumed": s.DidResume, "early_data": state.Used0RTT, "http": resp.ProtoMajor,
		"status": resp.StatusCode, "quic": events.snapshot(),
	})
}

func main() {
	if len(os.Args) != 3 {
		os.Exit(2)
	}
	port, err := strconv.ParseUint(os.Args[1], 10, 16)
	group, ok := map[string]tls.CurveID{"X25519": tls.X25519, "X25519MLKEM768": tls.X25519MLKEM768}[os.Args[2]]
	if err != nil || port == 0 || !ok {
		os.Exit(2)
	}
	ca, err := io.ReadAll(io.LimitReader(os.Stdin, 8192))
	roots := x509.NewCertPool()
	if err != nil || len(ca) >= 8192 || !roots.AppendCertsFromPEM(ca) || probe(int(port), group, roots) != nil {
		fmt.Fprintln(os.Stderr, "loopback H3 policy observation failed")
		os.Exit(1)
	}
}
