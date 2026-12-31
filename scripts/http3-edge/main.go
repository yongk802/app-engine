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
	finish, err := startSchedulingTrial(cfg)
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
	err = run(ctx, cfg, target, os.Stdout)
	if finish != nil {
		return errors.Join(err, finish())
	}
	return err
}

func run(ctx context.Context, cfg config, target *url.URL, ready io.Writer) error {
	return runWithReports(ctx, cfg, target, ready, os.Stderr)
}

func runWithReports(ctx context.Context, cfg config, target *url.URL, ready, reports io.Writer) error {
	backend, err := newBackendTransports(cfg, target)
	if err != nil {
		return err
	}
	defer backend.close()
	edgeCert, err := tls.X509KeyPair([]byte(cfg.EdgeCert), []byte(cfg.EdgeKey))
	if err != nil {
		return errors.New("invalid edge server credentials")
	}
	listener, packet, err := bindFrontend(cfg.Listen, cfg.UDP, net.ListenPacket)
	if err != nil {
		return err
	}
	defer listener.Close()
	if packet != nil {
		defer packet.Close()
	}

	probe, cancelProbe := context.WithTimeout(ctx, 3*time.Second)
	err = probeUpstream(probe, target, backend.pooled.TLSClientConfig, cfg.Generation, listener.Addr().String())
	cancelProbe()
	if err != nil {
		return err
	}

	port := listener.Addr().(*net.TCPAddr).Port
	budget := budgetFor(cfg.CreditDir)
	if !budget.valid() {
		return errors.New("configured payload reservation exceeds the lab limits")
	}
	credits := &creditCounters{}
	handler := buildProfileBridge(target, cfg.Generation, cfg.Advertise, port, backend, cfg.CreditDir, credits, cfg.StaticLab)
	connections := &resourceGate{limit: maxFrontendConnections}
	var diagnostics *edgeDiagnostics
	var normalShutdown bool
	defer func() {
		report := struct {
			Delivery         map[string]uint64 `json:"delivery,omitempty"`
			Credits          map[string]any    `json:"credits,omitempty"`
			PrivateReads     map[string]int    `json:"private_reads,omitempty"`
			Connections      edgeGateSnapshot  `json:"connections"`
			Exchanges        edgeGateSnapshot  `json:"exchanges"`
			ResponseBuffers  int32             `json:"response_buffers_allocated"`
			ResponseIdle     int               `json:"response_buffers_idle"`
			ReceiveWindow    int               `json:"receive_window_per_connection_bytes"`
			StreamWindow     int               `json:"receive_window_per_stream_bytes"`
			MaximumStreams   int               `json:"max_request_streams_per_connection"`
			UploadChunkBytes int               `json:"upload_chunk_bytes"`
			CopyChunkBytes   int               `json:"response_copy_chunk_bytes"`
		}{
			Connections: connections.snapshot(), Exchanges: handler.exchanges.snapshot(),
			ResponseBuffers: handler.buffers.allocated.Load(), ResponseIdle: len(handler.buffers.idle),
			ReceiveWindow: budget.connection, StreamWindow: budget.stream,
			MaximumStreams: maxRequestStreams, UploadChunkBytes: budget.chunk, CopyChunkBytes: budget.chunk,
		}
		if cfg.CreditDir != "" {
			report.Credits = credits.snapshot(budget)
		}
		if traceDelivery && handler.delivery != nil {
			report.Delivery = handler.delivery.counts()
		}
		if backend.reads != nil {
			report.PrivateReads = backend.reads.counts()
			backend.close()
			report.PrivateReads["remaining_sockets"] = len(backend.sockets)
		}
		var resourceLine, diagnosticLine []byte
		if data, err := json.Marshal(report); err == nil {
			resourceLine = fmt.Appendf(nil, "app-engine edge resources %s\n", data)
		}
		if normalShutdown && diagnostics != nil {
			diagnosticLine = diagnostics.line(connections, handler.exchanges, credits)
		}
		writeShutdownReports(reports, resourceLine, diagnosticLine)
	}()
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
		HTTP2: &http.HTTP2Config{
			MaxConcurrentStreams: maxRequestStreams, MaxReadFrameSize: 16 << 10,
			MaxReceiveBufferPerStream:     budget.stream,
			MaxReceiveBufferPerConnection: budget.connection,
		},
	}
	if cfg.Diagnostics {
		diagnostics = newEdgeDiagnostics()
	}
	connectionContext := func(ctx context.Context) context.Context {
		if diagnostics != nil {
			ctx = diagnostics.connection(ctx)
		}
		if backend.reads != nil {
			ctx = readConnection(ctx)
		}
		return ctx
	}
	if diagnostics != nil || backend.reads != nil {
		tcp.ConnContext = func(ctx context.Context, _ net.Conn) context.Context {
			return connectionContext(ctx)
		}
		if leaseStatic && cfg.StaticLab && backend.reads != nil {
			backend.reads.watchTCP(tcp)
		}
	}
	serveErrors := make(chan error, 2)

	var h3 *http3.Server
	if cfg.UDP {
		transport := &quic.Transport{
			Conn:                packet,
			VerifySourceAddress: func(net.Addr) bool { return true },
			ConnContext: func(connection context.Context, _ *quic.ClientInfo) (context.Context, error) {
				if !connections.acquire() {
					return nil, errors.New("QUIC connection capacity reached")
				}
				context.AfterFunc(connection, connections.release)
				return connection, nil
			},
		}
		defer transport.Close()
		h3Listener, err := transport.Listen(http3.ConfigureTLSConfig(cfg.tlsConfig(edgeCert)), &quic.Config{
			Allow0RTT: false, MaxIdleTimeout: idleTimeout, MaxIncomingStreams: maxRequestStreams,
			InitialStreamReceiveWindow: uint64(budget.stream), MaxStreamReceiveWindow: uint64(budget.stream),
			InitialConnectionReceiveWindow: uint64(budget.connection), MaxConnectionReceiveWindow: uint64(budget.connection),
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
		if diagnostics != nil || backend.reads != nil {
			h3.ConnContext = func(ctx context.Context, conn *quic.Conn) context.Context {
				ctx = connectionContext(ctx)
				if leaseStatic && cfg.StaticLab && backend.reads != nil {
					source := ctx.Value(sourceKey{}).(*readSource)
					context.AfterFunc(conn.Context(), func() { backend.reads.retire(source, true) })
				}
				return ctx
			}
		}
		go func() { serveErrors <- h3.ServeListener(h3Listener) }()
	}
	go func() {
		serveErrors <- tcp.ServeTLS(cappedListener{listener, connections}, "", "")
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
		normalShutdown = true
		return nil
	case <-serveErrors:
		shutdown(tcp, h3)
		return errors.New("edge listener stopped")
	}
}

// At process exit even the first line can block on an unread stderr pipe.
// Give both writes one budget. Never start the second after a partial or
// expired first write. A blocked writer is left to process teardown.
func writeShutdownReports(out io.Writer, resources, diagnostics []byte) {
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	done := make(chan struct{})
	go func() {
		defer close(done)
		for _, line := range [][]byte{resources, diagnostics} {
			if len(line) == 0 {
				continue
			}
			if ctx.Err() != nil {
				return
			}
			if n, err := out.Write(line); err != nil || n != len(line) {
				return
			}
		}
	}()
	select {
	case <-done:
	case <-ctx.Done():
	}
}

// cappedListener bounds accepted sockets before the TCP TLS handshake.
type cappedListener struct {
	net.Listener
	connections *resourceGate
}

func (l cappedListener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		if l.connections.acquire() {
			return &countedConn{Conn: conn, release: l.connections.release}, nil
		}
		_ = conn.Close()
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
