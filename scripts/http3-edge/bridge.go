package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"
	"sync"
	"time"
)

const (
	contextHeader         = "X-App-Engine-Lab-Context"
	altSvcHeader          = "Alt-Svc"
	maxBackendSockets     = 128
	maxIdleBackendSockets = 32
)

type bridgeContext struct {
	Version    string `json:"version"`
	Generation string `json:"generation"`
	RequestID  string `json:"request_id"`
	Scheme     string `json:"scheme"`
	Authority  string `json:"authority"`
	ClientIP   string `json:"client_ip"`
}

type bridgeHandler struct {
	http.Handler
	exchanges *resourceGate
	buffers   *proxyBuffers
}

func newBridge(target *url.URL, generation string, advertise bool, port int, transport http.RoundTripper) *bridgeHandler {
	return buildBridge(target, generation, advertise, port, transport, "", nil)
}

func buildBridge(target *url.URL, generation string, advertise bool, port int,
	transport http.RoundTripper, directory string, stats *creditCounters) *bridgeHandler {
	budget := budgetFor(directory)
	var altSvc string
	if advertise {
		altSvc = fmt.Sprintf("h3=\":%d\"; ma=60", port)
	}
	exchanges := &resourceGate{limit: maxExchanges}
	buffers := &proxyBuffers{idle: make(chan []byte, maxExchanges), size: budget.chunk}
	proxy := &httputil.ReverseProxy{
		Transport:     transport,
		BufferPool:    buffers,
		FlushInterval: -1,
		ErrorLog:      log.New(io.Discard, "", 0),
		Rewrite: func(req *httputil.ProxyRequest) {
			req.SetURL(target)
			req.Out.Host = req.In.Host
			// Preserve the exact query for the existing application router.
			req.Out.URL.RawQuery = req.In.URL.RawQuery
			for name := range req.Out.Header {
				key := strings.ToLower(name)
				switch {
				case strings.HasPrefix(key, "x-forwarded-"),
					key == "forwarded", key == "x-real-ip",
					key == "x-app-engine-mtls-proxy", key == "early-data",
					key == strings.ToLower(contextHeader), key == strings.ToLower(creditHeader):
					delete(req.Out.Header, name)
				}
			}
			if credit, ok := req.In.Context().Value(creditKey{}).(*exchangeCredit); ok {
				req.Out.Header.Set(creditHeader, credit.name)
			}
			clientIP, _, _ := net.SplitHostPort(req.In.RemoteAddr)
			req.Out.Header.Set(contextHeader, encodeBridgeContext(generation, req.In.Host, clientIP))
		},
		ModifyResponse: func(resp *http.Response) error {
			if stats != nil && resp.StatusCode == http.StatusBadGateway {
				stats.engine502.Add(1)
			}
			enrolled := resp.Header.Get(creditHeader) == "1"
			resp.Header.Del(creditHeader)
			resp.Trailer.Del(creditHeader)
			if resp.Request != nil {
				if credit, ok := resp.Request.Context().Value(creditKey{}).(*exchangeCredit); ok {
					if enrolled {
						resp.Body = &creditDownload{ReadCloser: resp.Body, exchange: credit}
					} else if resp.StatusCode >= 200 && resp.StatusCode < 300 {
						return errors.New("managed response missing receiver contract")
					}
				}
			}
			resp.Header.Del(altSvcHeader)
			resp.Trailer.Del(altSvcHeader)
			resp.Body = &altSvcFilteredBody{ReadCloser: resp.Body, response: resp}
			if altSvc != "" {
				resp.Header.Set(altSvcHeader, altSvc)
			}
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			if stats != nil {
				stats.requestFailure(r, err)
			}
			http.Error(w, "upstream unavailable", http.StatusBadGateway)
		},
	}

	handler := http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		if req.Method == http.MethodConnect || req.Header.Get("Upgrade") != "" {
			http.Error(w, "protocol upgrade unavailable", http.StatusNotImplemented)
			return
		}
		ip, _, err := net.SplitHostPort(req.RemoteAddr)
		if err != nil || !net.ParseIP(ip).IsLoopback() || req.Host == "" || len(req.Host) > 255 {
			http.Error(w, "invalid request metadata", http.StatusBadRequest)
			return
		}
		if !exchanges.acquire() {
			http.Error(w, "edge busy", http.StatusServiceUnavailable)
			return
		}
		defer exchanges.release()
		if req.ProtoMajor == 1 && req.Body != nil && req.Body != http.NoBody {
			// Send early application responses before discarding unread body bytes.
			_ = http.NewResponseController(w).EnableFullDuplex()
		}
		if directory != "" && managedProxy(req.URL.Path) {
			credit, err := openCredit(req.Context(), directory, stats)
			if err != nil {
				http.Error(w, "credit unavailable", http.StatusServiceUnavailable)
				return
			}
			defer credit.close()
			req = req.WithContext(context.WithValue(req.Context(), creditKey{}, credit))
			if req.Body != nil && req.Body != http.NoBody {
				req.Body = credit.upload(req.Body)
			}
		} else if req.Body != nil && req.Body != http.NoBody {
			req.Body = chunkedRequestBody{req.Body, budget.chunk}
		}
		proxy.ServeHTTP(edgeResponse{ResponseWriter: w}, req)
	})
	return &bridgeHandler{Handler: handler, exchanges: exchanges, buffers: buffers}
}

func encodeBridgeContext(generation, authority, clientIP string) string {
	context := bridgeContext{
		Version: "1.0", Generation: generation, RequestID: requestID(),
		Scheme: "https", Authority: authority, ClientIP: clientIP,
	}
	// Every field is a JSON string, so encoding cannot fail.
	envelope, _ := json.Marshal(context)
	return base64.RawURLEncoding.EncodeToString(envelope)
}

type edgeResponse struct {
	http.ResponseWriter
}

func (w edgeResponse) Unwrap() http.ResponseWriter { return w.ResponseWriter }

func (w edgeResponse) WriteHeader(status int) {
	// The reverse proxy also copies headers on interim responses.
	if status < 200 {
		w.Header().Del(creditHeader)
		w.Header().Del(altSvcHeader)
	}
	w.ResponseWriter.WriteHeader(status)
}

type altSvcFilteredBody struct {
	io.ReadCloser
	response *http.Response
}

func (b *altSvcFilteredBody) Close() error {
	err := b.ReadCloser.Close()
	// The transport can populate response trailers while reading the body.
	b.response.Trailer.Del(creditHeader)
	b.response.Trailer.Del(altSvcHeader)
	return err
}

type backendTransports struct {
	pooled *http.Transport
	fresh  *http.Transport
}

func (t backendTransports) RoundTrip(r *http.Request) (*http.Response, error) {
	// Go can retry a reused socket on eligible requests. Reuse only the
	// read-only engine metadata call so unknown application effects never
	// enter that retry path, even with an Idempotency-Key supplied by a caller.
	if (r.Method == http.MethodGet || r.Method == http.MethodHead) &&
		r.URL.EscapedPath() == "/api/engine" && r.URL.RawQuery == "" &&
		!r.URL.ForceQuery && (r.Body == nil || r.Body == http.NoBody) {
		return t.pooled.RoundTrip(r)
	}
	return t.fresh.RoundTrip(r)
}

type countedConn struct {
	net.Conn
	release func()
	once    sync.Once
}

func (c *countedConn) Close() error {
	err := c.Conn.Close()
	c.once.Do(c.release)
	return err
}

func newBackendTransports(cfg config, target *url.URL) (backendTransports, error) {
	trust, err := upstreamTLS(cfg)
	if err != nil {
		return backendTransports{}, err
	}
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	sockets := make(chan struct{}, maxBackendSockets)
	dialer := &net.Dialer{Timeout: 3 * time.Second}
	if cfg.CreditDir != "" {
		if err := setCreditSocketLimits(dialer); err != nil {
			return backendTransports{}, err
		}
	}
	pooled := &http.Transport{
		Protocols:              protocols,
		TLSClientConfig:        trust,
		TLSHandshakeTimeout:    3 * time.Second,
		ExpectContinueTimeout:  2 * time.Second,
		IdleConnTimeout:        30 * time.Second,
		MaxIdleConns:           maxIdleBackendSockets,
		MaxIdleConnsPerHost:    maxIdleBackendSockets,
		MaxConnsPerHost:        maxBackendSockets,
		MaxResponseHeaderBytes: 64 * 1024,
		DisableCompression:     true,
		DialContext: func(ctx context.Context, _, address string) (net.Conn, error) {
			if address != target.Host {
				return nil, errors.New("unexpected upstream address")
			}
			select {
			case sockets <- struct{}{}:
			default:
				return nil, errors.New("upstream connection capacity reached")
			}
			release := func() { <-sockets }
			conn, err := dialer.DialContext(ctx, "tcp4", target.Host)
			if err != nil {
				release()
				return nil, err
			}
			return &countedConn{Conn: conn, release: release}, nil
		},
	}
	fresh := pooled.Clone()
	fresh.DisableKeepAlives = true
	return backendTransports{pooled: pooled, fresh: fresh}, nil
}

func (t backendTransports) close() {
	t.pooled.CloseIdleConnections()
	t.fresh.CloseIdleConnections()
}
