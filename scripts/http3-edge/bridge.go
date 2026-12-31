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
	StaticRead string `json:"static_read,omitempty"`
}

type bridgeHandler struct {
	http.Handler
	exchanges *resourceGate
	buffers   *proxyBuffers
	delivery  *deliveryMeter
}

func newBridge(target *url.URL, generation string, advertise bool, port int, transport http.RoundTripper) *bridgeHandler {
	return buildBridge(target, generation, advertise, port, transport, "", nil)
}

func buildBridge(target *url.URL, generation string, advertise bool, port int,
	transport http.RoundTripper, directory string, stats *creditCounters) *bridgeHandler {
	return buildProfileBridge(target, generation, advertise, port, transport, directory, stats, false)
}

func buildProfileBridge(target *url.URL, generation string, advertise bool, port int,
	transport http.RoundTripper, directory string, stats *creditCounters, static bool) *bridgeHandler {
	budget := budgetFor(directory)
	var altSvc string
	if advertise {
		altSvc = fmt.Sprintf("h3=\":%d\"; ma=60", port)
	}
	exchanges := &resourceGate{limit: maxExchanges}
	buffers := &proxyBuffers{idle: make(chan []byte, maxExchanges), size: budget.chunk}
	var delivery *deliveryMeter
	if traceDelivery && directory == "" {
		delivery = new(deliveryMeter)
		transport = measuredPrivate{transport, delivery}
	}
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
					key == strings.ToLower(contextHeader), key == strings.ToLower(creditHeader),
					key == "x-app-engine-lab-static":
					delete(req.Out.Header, name)
				}
			}
			if credit, ok := req.In.Context().Value(creditKey{}).(*exchangeCredit); ok {
				req.Out.Header.Set(creditHeader, credit.name)
			}
			clientIP, _, _ := net.SplitHostPort(req.In.RemoteAddr)
			envelope := newBridgeContext(generation, req.In.Host, clientIP, observationFor(req.In))
			if studyStatic && static && directory == "" && !studyPrivateReads {
				if h3Identity && req.In.URL.Path == enginePath {
					scopeIdentity(req, port)
				} else {
					requestStatic(req, port, &envelope, delivery)
				}
			}
			req.Out.Header.Set(contextHeader, envelope.encode())
			if studyPrivateReads && directory == "" {
				scopeRead(req)
			}
		},
		ModifyResponse: func(resp *http.Response) error {
			if studyStatic && static && directory == "" && !studyPrivateReads {
				confirmedStatic(resp, delivery)
			}
			resp.Header.Del(staticHeader)
			resp.Trailer.Del(staticHeader)
			if stats != nil && resp.StatusCode == http.StatusBadGateway {
				stats.engine502.Add(1)
			}
			enrolled := resp.Header.Get(creditHeader) == "1"
			resp.Header.Del(creditHeader)
			resp.Trailer.Del(creditHeader)
			if resp.Request != nil {
				obs := observationFor(resp.Request)
				if obs != nil {
					obs.Backhaul = negotiatedTLS(resp.TLS)
				}
				if credit, ok := resp.Request.Context().Value(creditKey{}).(*exchangeCredit); ok {
					if enrolled {
						resp.Body = &creditDownload{ReadCloser: resp.Body, exchange: credit}
					} else if resp.StatusCode >= 200 && resp.StatusCode < 300 {
						return errors.New("managed response missing receiver contract")
					}
				}
				if obs != nil {
					resp.Body = observedBody{resp.Body, obs, resp.StatusCode}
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
		if (studyPrivateReads || (studyStatic && static)) && directory == "" && req.ProtoMajor == 3 {
			req = keepOriginalTrailers(req)
		}
		req, obs := beginObservation(req)
		if obs != nil {
			defer obs.finish(req.Context())
		}
		if req.Method == http.MethodConnect || req.Header.Get("Upgrade") != "" {
			if obs != nil {
				obs.Outcome = "rejected"
			}
			http.Error(w, "protocol upgrade unavailable", http.StatusNotImplemented)
			return
		}
		ip, _, err := net.SplitHostPort(req.RemoteAddr)
		if err != nil || !net.ParseIP(ip).IsLoopback() || req.Host == "" || len(req.Host) > 255 {
			if obs != nil {
				obs.Outcome = "rejected"
			}
			http.Error(w, "invalid request metadata", http.StatusBadRequest)
			return
		}
		if !exchanges.acquire() {
			if obs != nil {
				obs.Outcome = "busy"
			}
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
		if traceDelivery && delivery != nil {
			w = measuredWriter{w, delivery}
		}
		if leaseStatic && static && req.Method == http.MethodGet && (strings.HasPrefix(req.URL.Path, "/apps/") ||
			(h3Identity && req.ProtoMajor == 3 && req.URL.Path == enginePath)) {
			w, req = watchStaticWrites(w, req)
		}
		response := edgeResponse{ResponseWriter: w}
		if obs == nil {
			proxy.ServeHTTP(response, req)
			return
		}
		proxy.ServeHTTP(observedResponse{response, obs}, req)
		if obs.result != "" {
			obs.Outcome = obs.result
		}
	})
	return &bridgeHandler{Handler: handler, exchanges: exchanges, buffers: buffers, delivery: delivery}
}

func encodeBridgeContext(generation, authority, clientIP string, obs *observation) string {
	return newBridgeContext(generation, authority, clientIP, obs).encode()
}

func newBridgeContext(generation, authority, clientIP string, obs *observation) bridgeContext {
	context := bridgeContext{
		Version: "1.0", Generation: generation, RequestID: requestID(),
		Scheme: "https", Authority: authority, ClientIP: clientIP,
	}
	if obs != nil {
		// Retain only the generated ID, never a pointer into the envelope.
		obs.RequestID = new(context.RequestID)
	}
	return context
}

func (context bridgeContext) encode() string {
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
		w.Header().Del(staticHeader)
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
	b.response.Trailer.Del(staticHeader)
	b.response.Trailer.Del(altSvcHeader)
	return err
}

type backendTransports struct {
	pooled  *http.Transport
	fresh   *http.Transport
	reads   *readLeases
	sockets chan struct{}
}

func (t backendTransports) RoundTrip(r *http.Request) (*http.Response, error) {
	if leaseStatic && t.reads != nil && t.reads.static {
		// Retire the previous lease on any transition off the eligible path,
		// including a credentialed read on the same incoming connection.
		if _, ok := r.Context().Value(readKey{}).(readScope); !ok {
			if source, _ := r.Context().Value(sourceKey{}).(*readSource); source != nil {
				t.reads.retire(source, false)
			}
		}
	}
	// The opt-in H3 identity path must never reach the retrying pool.
	if h3Identity && t.reads != nil && t.reads.static {
		if k, ok := r.Context().Value(readKey{}).(readScope); ok && k.identity {
			return t.reads.send(r, k)
		}
	}
	// The general HTTP pool can retry. Only engine metadata may enter
	// that path, even with an Idempotency-Key supplied by a caller.
	// The separate read experiment uses one explicit ClientConn attempt.
	if (r.Method == http.MethodGet || r.Method == http.MethodHead) &&
		r.URL.EscapedPath() == "/api/engine" && r.URL.RawQuery == "" &&
		!r.URL.ForceQuery && (r.Body == nil || r.Body == http.NoBody) {
		return t.pooled.RoundTrip(r)
	}
	if t.reads != nil {
		if k, ok := r.Context().Value(readKey{}).(readScope); ok {
			return t.reads.send(r, k)
		}
	}
	resp, err := t.fresh.RoundTrip(r)
	if leaseStatic && t.reads != nil && t.reads.static && err == nil {
		t.reads.recordLateFIN(r, resp)
	}
	return resp, err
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
			conn, err := dialBackhaul(ctx, dialer, target.Host)
			if err != nil {
				release()
				return nil, err
			}
			return &countedConn{Conn: conn, release: release}, nil
		},
	}
	fresh := pooled.Clone()
	fresh.DisableKeepAlives = true
	backends := backendTransports{pooled: pooled, fresh: fresh, sockets: sockets}
	if (studyPrivateReads || (leaseStatic && cfg.StaticLab)) && cfg.CreditDir == "" {
		pooled.MaxIdleConns -= readIdleLimit
		pooled.MaxIdleConnsPerHost -= readIdleLimit
		backends.reads = newReadLeases(pooled, target.Host)
		backends.reads.static = leaseStatic && cfg.StaticLab
	}
	return backends, nil
}

func (t backendTransports) close() {
	if t.reads != nil {
		t.reads.close()
	}
	t.pooled.CloseIdleConnections()
	t.fresh.CloseIdleConnections()
}
