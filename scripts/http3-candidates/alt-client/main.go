// Command go-h3-alt-client exposes a private, synthetic-workload HTTP/3 client.
package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

const (
	poolHeader           = "X-Ae-H3-Pool"
	protocolHeader       = "X-Ae-H3-Protocol"
	statsPath            = "/__ae_h3_stats"
	maxHeaderBytes       = 64 * 1024
	maxConcurrentPerPool = 8
)

type pool struct {
	dialAttempts atomic.Uint64
	dials        atomic.Uint64
	active       atomic.Int64
	requests     atomic.Uint64
	completed    atomic.Uint64
	cancelled    atomic.Uint64
	verifiedH3   atomic.Bool
}

type statsRow struct {
	DialAttempts uint64 `json:"dial_attempts"`
	Dials        uint64 `json:"dials"`
	Active       int64  `json:"active"`
	Requests     uint64 `json:"requests"`
	Completed    uint64 `json:"completed"`
	Cancelled    uint64 `json:"cancelled"`
	LastALPN     string `json:"last_alpn"`
}

type poolStats struct {
	Pools []statsRow `json:"pools"`
}

func snapshot(pools []*pool) poolStats {
	rows := make([]statsRow, 0, len(pools))
	for _, p := range pools {
		row := statsRow{
			DialAttempts: p.dialAttempts.Load(), Dials: p.dials.Load(), Active: p.active.Load(),
			Requests: p.requests.Load(), Completed: p.completed.Load(), Cancelled: p.cancelled.Load(),
		}
		if p.verifiedH3.Load() {
			row.LastALPN = "h3"
		}
		rows = append(rows, row)
	}
	return poolStats{Pools: rows}
}

func newBridge(target *url.URL, pools []*pool, transports []http.RoundTripper) http.Handler {
	proxies := make([]*httputil.ReverseProxy, len(pools))
	for i, p := range pools {
		proxies[i] = &httputil.ReverseProxy{
			Transport: transports[i],
			Rewrite: func(request *httputil.ProxyRequest) {
				request.SetURL(target)
				request.Out.Host = request.In.Host
				request.Out.Header.Del(poolHeader)
				request.Out.Header.Del(protocolHeader)
				request.Out.Header.Del("Early-Data")
			},
			ModifyResponse: func(response *http.Response) error {
				tlsState := response.TLS
				if response.ProtoMajor != 3 || tlsState == nil || tlsState.NegotiatedProtocol != "h3" || len(tlsState.VerifiedChains) == 0 {
					return errors.New("candidate response lacks verified HTTP/3")
				}
				p.verifiedH3.Store(true)
				response.Header.Set(protocolHeader, "HTTP/3")
				return nil
			},
			ErrorHandler: func(writer http.ResponseWriter, request *http.Request, err error) {
				if request.Context().Err() == nil {
					log.Printf("loopback diagnostic upstream failure (%T)", err)
					http.Error(writer, "HTTP/3 diagnostic upstream failure", http.StatusBadGateway)
				}
			},
		}
	}
	return http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		if request.URL.Path == statsPath {
			if request.Method != http.MethodGet {
				writer.WriteHeader(http.StatusMethodNotAllowed)
				return
			}
			writer.Header().Set("Content-Type", "application/json")
			if err := json.NewEncoder(writer).Encode(snapshot(pools)); err != nil {
				log.Printf("write diagnostic counters: %v", err)
			}
			return
		}
		if request.Method != http.MethodGet && request.Method != http.MethodPost && request.Method != http.MethodDelete {
			writer.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		ids := request.Header.Values(poolHeader)
		if len(ids) != 1 {
			http.Error(writer, "provide one pool id", http.StatusBadRequest)
			return
		}
		id, err := strconv.Atoi(ids[0])
		if err != nil || id < 0 || id >= len(pools) {
			http.Error(writer, "invalid pool id", http.StatusBadRequest)
			return
		}
		p := pools[id]
		active := p.active.Add(1)
		defer p.active.Add(-1)
		if active > maxConcurrentPerPool {
			http.Error(writer, "diagnostic pool at capacity", http.StatusServiceUnavailable)
			return
		}
		p.requests.Add(1)
		defer func() {
			if request.Context().Err() != nil {
				p.cancelled.Add(1)
			}
		}()
		proxies[id].ServeHTTP(writer, request)
		if request.Context().Err() == nil {
			p.completed.Add(1)
		}
	})
}

func makeTransport(target *url.URL, p *pool, roots *x509.CertPool) *http3.Transport {
	return &http3.Transport{
		TLSClientConfig: &tls.Config{
			RootCAs: roots, MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
		},
		QUICConfig: &quic.Config{
			HandshakeIdleTimeout: 5 * time.Second,
			MaxIdleTimeout:       30 * time.Second,
		},
		DisableCompression:     true,
		MaxResponseHeaderBytes: maxHeaderBytes,
		Dial: func(ctx context.Context, address string, tlsConfig *tls.Config, config *quic.Config) (*quic.Conn, error) {
			if address != target.Host {
				return nil, errors.New("refused diagnostic dial outside fixed lab target")
			}
			p.dialAttempts.Add(1)
			conn, err := quic.DialAddr(ctx, address, tlsConfig, config)
			if err == nil {
				p.dials.Add(1)
			}
			return conn, err
		},
	}
}

func run(ctx context.Context, target *url.URL, socket string, stats string, count int, roots *x509.CertPool) error {
	pools := make([]*pool, count)
	transports := make([]http.RoundTripper, count)
	for i := range pools {
		pools[i] = &pool{}
		transport := makeTransport(target, pools[i], roots)
		defer transport.Close()
		transports[i] = transport
	}

	priorMask := syscall.Umask(0o077)
	listener, err := net.Listen("unix", socket)
	syscall.Umask(priorMask)
	if err != nil {
		return fmt.Errorf("listen on diagnostic socket: %w", err)
	}
	defer listener.Close()

	server := &http.Server{
		Handler: newBridge(target, pools, transports), ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout: 30 * time.Second, MaxHeaderBytes: maxHeaderBytes,
	}
	exited := make(chan error, 1)
	go func() { exited <- server.Serve(listener) }()
	select {
	case err := <-exited:
		return err
	case <-ctx.Done():
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	stopErr := server.Shutdown(shutdown)
	if stopErr != nil {
		stopErr = errors.Join(stopErr, server.Close())
	}
	if stats == "" {
		return stopErr
	}

	file, err := os.OpenFile(stats, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return errors.Join(stopErr, err)
	}
	encodeErr := json.NewEncoder(file).Encode(snapshot(pools))
	return errors.Join(stopErr, encodeErr, file.Close())
}

func allowedTarget(target *url.URL) bool {
	if target == nil || target.Scheme != "https" || target.User != nil || target.RawQuery != "" ||
		target.Fragment != "" || (target.Path != "" && target.Path != "/") {
		return false
	}
	port, err := strconv.ParseUint(target.Port(), 10, 16)
	if err != nil || port == 0 {
		return false
	}
	host := target.Hostname()
	return host == "127.0.0.1" || (host == "192.0.2.2" && os.Getenv("AE_LAB_SERVER_IP") == host)
}

func main() {
	socket := flag.String("socket", "", "private Unix socket path")
	targetArg := flag.String("target", "", "fixed lab HTTPS URL")
	caFile := flag.String("ca", "", "disposable fixture CA")
	stats := flag.String("stats", "", "optional final counter snapshot path")
	count := flag.Int("pools", 5, "number of independent logical pools")
	flag.Parse()
	target, err := url.Parse(*targetArg)
	if err != nil || !allowedTarget(target) || *socket == "" || os.Geteuid() == 0 || *count < 1 || *count > 5 {
		log.Fatal("diagnostic requires a private socket, an approved isolated lab target, and an unprivileged user")
	}
	ca, err := os.ReadFile(*caFile)
	if err != nil {
		log.Fatal(err)
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(ca) {
		log.Fatal("fixture CA contains no certificate")
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	if err := run(ctx, target, *socket, *stats, *count, roots); err != nil {
		log.Fatal(err)
	}
}
