// Command app-engine-go-h3 is a benchmark-only App Engine QUIC listener.
package main

import (
	"context"
	"crypto/tls"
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
	"runtime/debug"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

const (
	labIP          = "192.0.2.2"
	loopback       = "127.0.0.1"
	maxActive      = 128
	idleTimeout    = 30 * time.Second
	maxHeaderBytes = 64 * 1024
)

func allowedAddress(address, labAddress string) bool {
	host, portString, err := net.SplitHostPort(address)
	if err != nil {
		return false
	}
	port, err := strconv.ParseUint(portString, 10, 16)
	return err == nil && port != 0 && (host == loopback || (host == labIP && labAddress == labIP))
}

func tracesManagedShort(r *http.Request) bool {
	if r.Method != http.MethodGet || r.Header.Get("X-AE-Ingress-Trace") != "1" {
		return false
	}
	path, managed := strings.CutPrefix(r.URL.Path, "/api/app-engine/sessions/")
	session, short := strings.CutSuffix(path, "/proxy/short")
	return managed && short && session != "" && !strings.Contains(session, "/")
}

func newBridge(target *url.URL) (http.Handler, *http.Transport) {
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	transport := &http.Transport{
		Protocols:              protocols,
		DialContext:            (&net.Dialer{Timeout: 3 * time.Second}).DialContext,
		DisableCompression:     true,
		MaxIdleConns:           32,
		MaxIdleConnsPerHost:    32,
		MaxConnsPerHost:        maxActive,
		IdleConnTimeout:        idleTimeout,
		MaxResponseHeaderBytes: maxHeaderBytes,
	}
	proxy := &httputil.ReverseProxy{
		Transport: transport,
		Rewrite: func(r *httputil.ProxyRequest) {
			r.SetURL(target)
			r.Out.Host = r.In.Host
			r.SetXForwarded()
			r.Out.Header.Del("Early-Data")
		},
		ModifyResponse: func(response *http.Response) error {
			if tracesManagedShort(response.Request) {
				response.Header.Del("X-AE-Edge-Entered-Ns")
				response.Header.Set("X-AE-Edge-Headers-Ns", strconv.FormatInt(time.Now().UnixNano(), 10))
			}
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			if r.Context().Err() == nil {
				log.Printf("loopback bridge failure (%T)", err)
				http.Error(w, "loopback bridge failure", http.StatusBadGateway)
			}
		},
	}
	active := make(chan struct{}, maxActive)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if tracesManagedShort(r) {
			w.Header().Set("X-AE-Edge-Entered-Ns", strconv.FormatInt(time.Now().UnixNano(), 10))
		}
		select {
		case active <- struct{}{}:
			defer func() { <-active }()
			proxy.ServeHTTP(w, r)
		default:
			http.Error(w, "loopback bridge capacity reached", http.StatusServiceUnavailable)
		}
	}), transport
}

func run(ctx context.Context, listen, upstream string, cert tls.Certificate) error {
	bridge, transport := newBridge(&url.URL{Scheme: "http", Host: upstream})
	defer transport.CloseIdleConnections()
	tlsConfig := &tls.Config{
		MinVersion:             tls.VersionTLS13,
		MaxVersion:             tls.VersionTLS13,
		SessionTicketsDisabled: true,
		Certificates:           []tls.Certificate{cert},
	}
	h3 := &http3.Server{
		Addr:      listen,
		TLSConfig: http3.ConfigureTLSConfig(tlsConfig),
		QUICConfig: &quic.Config{
			Allow0RTT:          false,
			MaxIdleTimeout:     idleTimeout,
			MaxIncomingStreams: maxActive,
		},
		Handler:        bridge,
		MaxHeaderBytes: maxHeaderBytes,
		IdleTimeout:    idleTimeout,
	}
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	protocols.SetHTTP2(true)
	tcp := &http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if err := h3.SetQUICHeaders(w.Header()); err != nil {
				// The QUIC listener may still be starting. TCP can serve this request.
				log.Printf("HTTP/3 advertisement not ready (%T)", err)
			}
			bridge.ServeHTTP(w, r)
		}),
		TLSConfig:         tlsConfig.Clone(),
		Protocols:         protocols,
		ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout:       idleTimeout,
		MaxHeaderBytes:    maxHeaderBytes,
	}

	udp, err := net.ListenPacket("udp4", listen)
	if err != nil {
		return fmt.Errorf("listen QUIC: %w", err)
	}
	defer udp.Close()
	listener, err := net.Listen("tcp4", listen)
	if err != nil {
		return fmt.Errorf("listen TCP: %w", err)
	}
	defer listener.Close()

	exited := make(chan error, 2)
	go func() { exited <- h3.Serve(udp) }()
	go func() { exited <- tcp.ServeTLS(listener, "", "") }()

	var serveErr error
	select {
	case <-ctx.Done():
	case serveErr = <-exited:
	}
	shutdown, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	stopped := make(chan error, 1)
	go func() {
		if err := tcp.Shutdown(shutdown); err != nil {
			_ = tcp.Close()
			stopped <- err
			return
		}
		stopped <- nil
	}()
	return errors.Join(serveErr, h3.Shutdown(shutdown), <-stopped)
}

func main() {
	listen := flag.String("listen", "", "private benchmark address and port")
	upstream := flag.String("upstream", "", "loopback App Engine address and port")
	certFile := flag.String("cert", "", "disposable server certificate")
	keyFile := flag.String("key", "", "disposable server key")
	version := flag.Bool("version", false, "print build and QUIC library versions")
	flag.Parse()
	if *version {
		info, ok := debug.ReadBuildInfo()
		if !ok {
			log.Fatal("build version unavailable")
		}
		fmt.Println(info.GoVersion)
		for _, dependency := range info.Deps {
			if dependency.Path == "github.com/quic-go/quic-go" {
				fmt.Printf("%s %s\n", dependency.Path, dependency.Version)
			}
		}
		return
	}
	if os.Geteuid() == 0 || !allowedAddress(*listen, os.Getenv("AE_LAB_SERVER_IP")) || !allowedAddress(*upstream, "") {
		log.Fatal("candidate requires an unprivileged private lab listener and loopback upstream")
	}
	cert, err := tls.LoadX509KeyPair(*certFile, *keyFile)
	if err != nil {
		log.Fatalf("load benchmark certificate: %v", err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	if err := run(ctx, *listen, *upstream, cert); err != nil {
		log.Fatal(err)
	}
}
