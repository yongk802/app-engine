package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"sync"
	"time"
)

const timeout = 15 * time.Second

type sample struct {
	Worker      int    `json:"worker"`
	LatencyNS   int64  `json:"latency_ns"`
	TTFBNS      int64  `json:"ttfb_ns"`
	ConnectNS   int64  `json:"connect_ns"`
	HandshakeNS int64  `json:"handshake_ns"`
	Bytes       int    `json:"bytes"`
	Status      int    `json:"status"`
	HTTP        string `json:"http"`
	ALPN        string `json:"alpn"`
	TLS         string `json:"tls"`
	Group       string `json:"group"`
	Cipher      string `json:"cipher"`
	Resumed     bool   `json:"resumed"`
	Reused      bool   `json:"reused"`
	Dials       int    `json:"dials"`
	Handshakes  int    `json:"handshakes"`
	Error       string `json:"error"`
}

// Trace callbacks may run concurrently. Only copy observations to the
// published row after the response body has been closed.
type trace struct {
	mu                                     sync.Mutex
	dialStart, tlsStart                    time.Time
	dials, handshakes, connections, writes int
	writeFailed                            bool
	connectNS, handshakeNS                 int64
	info                                   httptrace.GotConnInfo
}

func (t *trace) hooks() *httptrace.ClientTrace {
	return &httptrace.ClientTrace{
		ConnectStart: func(_, _ string) {
			t.mu.Lock()
			defer t.mu.Unlock()
			t.dials++
			t.dialStart = time.Now()
		},
		ConnectDone: func(_, _ string, err error) {
			t.mu.Lock()
			defer t.mu.Unlock()
			if err == nil && !t.dialStart.IsZero() {
				t.connectNS = time.Since(t.dialStart).Nanoseconds()
			}
		},
		TLSHandshakeStart: func() {
			t.mu.Lock()
			defer t.mu.Unlock()
			t.handshakes++
			t.tlsStart = time.Now()
		},
		TLSHandshakeDone: func(_ tls.ConnectionState, err error) {
			t.mu.Lock()
			defer t.mu.Unlock()
			if err == nil && !t.tlsStart.IsZero() {
				t.handshakeNS = time.Since(t.tlsStart).Nanoseconds()
			}
		},
		GotConn: func(info httptrace.GotConnInfo) {
			t.mu.Lock()
			defer t.mu.Unlock()
			t.connections++
			t.info = info
		},
		WroteRequest: func(info httptrace.WroteRequestInfo) {
			t.mu.Lock()
			defer t.mu.Unlock()
			t.writes++
			t.writeFailed = info.Err != nil
		},
	}
}

type worker struct {
	cell
	id       int
	open     func() connection
	current  connection
	primed   net.Conn
	primedH3 any
	buf      [32 << 10]byte
}

func (w *worker) close() {
	if w.current != nil {
		w.current.CloseIdleConnections()
		w.current = nil
	}
}

func (w *worker) checkTrace(t *trace, s *sample, reuse bool) bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	if enableH3 && w.Protocol == "h3" {
		return t.writes == 1 && !t.writeFailed && w.checkH3(s, reuse)
	}
	s.Dials, s.Handshakes, s.Reused = t.dials, t.handshakes, t.info.Reused
	s.ConnectNS, s.HandshakeNS = t.connectNS, t.handshakeNS
	if t.connections != 1 || t.writes != 1 || t.writeFailed || t.info.Conn == nil || reuse != s.Reused {
		return false
	}
	if reuse {
		return t.info.Conn == w.primed && s.Dials == 0 && s.Handshakes == 0
	}
	if s.Dials != 1 || s.ConnectNS <= 0 {
		return false
	}
	if w.Mode == "warm" {
		w.primed = t.info.Conn
	}
	if w.alpn == "" {
		return s.Handshakes == 0
	}
	return s.Handshakes == 1 && s.HandshakeNS > 0
}

// In QUIC the connect and TLS phases overlap. Keep socket creation in
// connect_ns, followed by the entire verified QUIC dial in handshake_ns.
type h3Event struct {
	id                  any
	reused              bool
	dials, handshakes   int
	bindNS, handshakeNS int64
}

func (w *worker) checkH3(s *sample, reuse bool) bool {
	observed, ok := w.current.(interface{ lastH3Event() h3Event })
	if !ok {
		return false
	}
	ev := observed.lastH3Event()
	s.Dials, s.Handshakes, s.Reused = ev.dials, ev.handshakes, ev.reused
	s.ConnectNS, s.HandshakeNS = ev.bindNS, ev.handshakeNS
	if ev.id == nil || reuse != ev.reused {
		return false
	}
	if reuse {
		return ev.id == w.primedH3 && s.Dials == 0 && s.Handshakes == 0 && s.ConnectNS == 0 && s.HandshakeNS == 0
	}
	if w.Mode == "warm" {
		w.primedH3 = ev.id
	}
	return s.Dials == 1 && s.Handshakes == 1 && s.ConnectNS > 0 && s.HandshakeNS > 0
}

func (w *worker) checkResponse(resp *http.Response, s *sample) string {
	s.Status = resp.StatusCode
	if resp.ProtoMajor == 1 && resp.ProtoMinor == 1 {
		s.HTTP = "HTTP/1.1"
	} else if resp.ProtoMajor == 2 && resp.ProtoMinor == 0 {
		s.HTTP = "HTTP/2.0"
	} else if enableH3 && resp.ProtoMajor == 3 && resp.ProtoMinor == 0 {
		s.HTTP = "HTTP/3.0"
	}
	if state := resp.TLS; state != nil {
		s.Resumed = state.DidResume
		s.Cipher = tls.CipherSuiteName(state.CipherSuite)
		s.Group = state.CurveID.String()
		if state.Version == tls.VersionTLS13 {
			s.TLS = "TLS1.3"
		}
		if state.NegotiatedProtocol == "http/1.1" || state.NegotiatedProtocol == "h2" ||
			(enableH3 && state.NegotiatedProtocol == "h3") {
			s.ALPN = state.NegotiatedProtocol
		}
		if !state.HandshakeComplete || w.verifyTLS(*state) != nil {
			return "tls"
		}
	} else if w.alpn != "" {
		return "tls"
	}
	if s.HTTP == "" || (w.Protocol == "h2") != (resp.ProtoMajor == 2) ||
		(w.Protocol == "h3") != (resp.ProtoMajor == 3) {
		return "protocol"
	}
	if s.Status != http.StatusOK {
		return "status"
	}
	if e := resp.Header.Get("Content-Encoding"); (e != "" && e != "identity") || resp.Uncompressed {
		return "encoding"
	}
	return ""
}

func (w *worker) readBody(body io.Reader, s *sample, start time.Time) bool {
	// Bound even an unframed response to one extra byte and require exact EOF.
	r := io.LimitReader(body, int64(len(w.payload))+1)
	for {
		n, err := r.Read(w.buf[:])
		if n > 0 {
			if s.Bytes == 0 {
				s.TTFBNS = time.Since(start).Nanoseconds()
			}
			offset := s.Bytes
			s.Bytes += n
			if s.Bytes > len(w.payload) || !bytes.Equal(w.buf[:n], w.payload[offset:s.Bytes]) {
				return false
			}
		}
		if err != nil {
			return err == io.EOF && s.Bytes == len(w.payload)
		}
	}
}

func (w *worker) measure(parent context.Context, reuse bool) (s sample) {
	s.Worker = w.id
	if parent.Err() != nil {
		s.Error = "deadline"
		return
	}
	if w.current == nil {
		w.current = w.open()
	}
	if w.Mode == "fresh" {
		defer w.close()
	}
	ctx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()
	t := new(trace)
	start := time.Now()
	req, err := http.NewRequestWithContext(httptrace.WithClientTrace(ctx, t.hooks()), "GET", w.url, nil)
	if err != nil {
		s.Error = "request"
		return
	}
	req.Header.Set("Accept-Encoding", "identity")
	resp, err := w.current.RoundTrip(req)
	if err != nil {
		s.Error = "transport"
	} else {
		s.Error = w.checkResponse(resp, &s)
		if s.Error == "" && !w.readBody(resp.Body, &s, start) {
			s.Error = "body"
		}
		if resp.Body.Close() != nil && s.Error == "" {
			s.Error = "close"
		}
	}
	s.LatencyNS = time.Since(start).Nanoseconds()
	if !w.checkTrace(t, &s, reuse) && s.Error == "" {
		s.Error = "connection"
	}
	if ctx.Err() != nil {
		s.Error = "deadline"
	}
	return
}
