package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

const (
	headerTimeout = 5 * time.Second
	idleTimeout   = 30 * time.Second
	drainTimeout  = 3 * time.Second
)

type readyMessage struct {
	Version    int    `json:"version"`
	Generation string `json:"generation"`
	State      string `json:"state"`
	Port       int    `json:"port"`
	UDP        bool   `json:"udp"`
	TLSProfile string `json:"tls_profile,omitempty"`
}

func main() {
	if err := serveStdio(); err != nil {
		fmt.Fprintln(os.Stderr, "http3 edge:", err)
		os.Exit(1)
	}
}

func serveStdio() error {
	if len(os.Args) != 1 {
		return errors.New("unexpected arguments")
	}
	input := bufio.NewReaderSize(os.Stdin, maxBootstrapBytes)
	cfg, target, err := readConfig(input)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go func() {
		// The owner keeps stdin open for the lifetime of this generation.
		// Unexpected bytes and EOF both shut down the edge.
		_, _ = input.ReadByte()
		stop()
	}()
	return run(ctx, cfg, target, os.Stdout)
}

func run(ctx context.Context, cfg config, target *url.URL, ready io.Writer) error {
	backend, err := newBackendTransports(cfg, target)
	if err != nil {
		return err
	}
	defer backend.close()
	edgeCert, err := tls.X509KeyPair([]byte(cfg.EdgeCert), []byte(cfg.EdgeKey))
	if err != nil {
		return errors.New("invalid edge server credentials")
	}
	listener, err := net.Listen("tcp4", cfg.Listen)
	if err != nil {
		return errors.New("TCP listener unavailable")
	}
	defer listener.Close()

	probe, cancelProbe := context.WithTimeout(ctx, 3*time.Second)
	err = probeUpstream(probe, target, backend.pooled.TLSClientConfig, cfg.Generation, listener.Addr().String())
	cancelProbe()
	if err != nil {
		return err
	}

	port := listener.Addr().(*net.TCPAddr).Port
	handler := newBridge(target, cfg.Generation, cfg.Advertise, port, backend)
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	protocols.SetHTTP2(true)
	tcp := &http.Server{
		Handler:           handler,
		TLSConfig:         cfg.tlsConfig(edgeCert),
		Protocols:         protocols,
		ReadHeaderTimeout: headerTimeout,
		ReadTimeout:       30 * time.Second,
		IdleTimeout:       idleTimeout,
		MaxHeaderBytes:    64 * 1024,
		ErrorLog:          log.New(io.Discard, "", 0),
		HTTP2:             &http.HTTP2Config{MaxConcurrentStreams: maxExchanges},
	}
	serveErrors := make(chan error, 2)

	var h3 *http3.Server
	if cfg.UDP {
		packet, err := net.ListenPacket("udp4", listener.Addr().String())
		if err != nil {
			return errors.New("UDP listener unavailable")
		}
		defer packet.Close()
		connections := make(chan struct{}, maxExchanges)
		transport := &quic.Transport{
			Conn:                packet,
			VerifySourceAddress: func(net.Addr) bool { return true },
			ConnContext: func(connection context.Context, _ *quic.ClientInfo) (context.Context, error) {
				select {
				case connections <- struct{}{}:
					context.AfterFunc(connection, func() { <-connections })
					return connection, nil
				default:
					return nil, errors.New("QUIC connection capacity reached")
				}
			},
		}
		defer transport.Close()
		h3Listener, err := transport.Listen(http3.ConfigureTLSConfig(cfg.tlsConfig(edgeCert)), &quic.Config{
			Allow0RTT:          false,
			MaxIdleTimeout:     idleTimeout,
			MaxIncomingStreams: maxExchanges,
		})
		if err != nil {
			return errors.New("QUIC listener unavailable")
		}
		defer h3Listener.Close()
		h3 = &http3.Server{
			Handler:        handler,
			IdleTimeout:    idleTimeout,
			MaxHeaderBytes: 64 * 1024,
		}
		go func() { serveErrors <- h3.ServeListener(h3Listener) }()
	}
	go func() {
		serveErrors <- tcp.ServeTLS(cappedListener{listener, make(chan struct{}, maxExchanges)}, "", "")
	}()

	if err := json.NewEncoder(ready).Encode(readyMessage{
		Version: 1, Generation: cfg.Generation, State: "ready", Port: port, UDP: cfg.UDP, TLSProfile: cfg.TLSProfile,
	}); err != nil {
		shutdown(tcp, h3)
		return errors.New("readiness could not be delivered")
	}
	select {
	case <-ctx.Done():
		shutdown(tcp, h3)
		return nil
	case <-serveErrors:
		shutdown(tcp, h3)
		return errors.New("edge listener stopped")
	}
}

// cappedListener bounds accepted sockets before the TCP TLS handshake.
type cappedListener struct {
	net.Listener
	slots chan struct{}
}

func (l cappedListener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		select {
		case l.slots <- struct{}{}:
			return &countedConn{Conn: conn, release: func() { <-l.slots }}, nil
		default:
			_ = conn.Close()
		}
	}
}

func shutdown(tcp *http.Server, h3 *http3.Server) {
	deadline, cancel := context.WithTimeout(context.Background(), drainTimeout)
	defer cancel()
	quicDone := make(chan struct{})
	if h3 != nil {
		go func() {
			defer close(quicDone)
			_ = h3.Shutdown(deadline)
		}()
	} else {
		close(quicDone)
	}
	if err := tcp.Shutdown(deadline); err != nil {
		_ = tcp.Close()
	}
	<-quicDone
}
