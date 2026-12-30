// Command cancel-client measures only the private synthetic App Engine fixture.
// The session, CA and expected child arrive over stdin. Never echo errors or input.
package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net"
	"net/http"
	"os"
	"regexp"
	"strings"
	"sync/atomic"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

type input struct {
	Profile, Session, Root string
	Port, Child, Samples   int
}

var session = regexp.MustCompile("^[0-9a-f]{32}$")
var protocols = map[string]string{"direct": "", "asgi": "", "edge-h1": "http/1.1", "edge-h2": "h2", "edge-h3": "h3"}
var invalid = errors.New("invalid synthetic fixture")

func (i input) check() error {
	alpn, known := protocols[i.Profile]
	if !known || (alpn == "") != (i.Root == "") || i.Child <= 1 || !session.MatchString(i.Session) ||
		i.Port < 1024 || i.Port > 65535 || (i.Samples != 2 && i.Samples != 40) {
		return invalid
	}
	return nil
}

type link struct {
	blocked          atomic.Bool
	attempts, denied atomic.Int64
}

func (l *link) allow() bool {
	if l.blocked.Load() {
		l.denied.Add(1)
		return false
	}
	l.attempts.Add(1)
	return true
}

type lane struct {
	input
	base, alpn string
	client     *http.Client
	path       *link
	close      func() error
}

func (i input) open(l *link) (*lane, error) {
	if err := i.check(); err != nil {
		return nil, err
	}
	target := fmt.Sprintf("127.0.0.1:%d", i.Port)
	protocol := protocols[i.Profile]
	tlsConfig := &tls.Config{MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
		CurvePreferences: []tls.CurveID{tls.X25519MLKEM768}, RootCAs: x509.NewCertPool()}
	scheme := "http"
	if protocol != "" {
		if !tlsConfig.RootCAs.AppendCertsFromPEM([]byte(i.Root)) {
			return nil, invalid
		}
		scheme = "https"
		tlsConfig.NextProtos = []string{protocol}
	}
	c := &http.Client{Timeout: 6 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	r := &lane{input: i, client: c, alpn: protocol, path: l, base: scheme + "://" + target + "/api/app-engine/sessions/" + i.Session + "/proxy/"}
	if protocol == "h3" {
		t := &http3.Transport{TLSClientConfig: tlsConfig, DisableCompression: true}
		t.Dial = func(ctx context.Context, address string, cfg *tls.Config, q *quic.Config) (*quic.Conn, error) {
			if address != target || !l.allow() {
				return nil, invalid
			}
			return quic.DialAddr(ctx, target, cfg, q)
		}
		c.Transport = t
		r.close = t.Close
	} else {
		p := new(http.Protocols)
		p.SetHTTP1(protocol != "h2")
		p.SetHTTP2(protocol == "h2")
		t := &http.Transport{TLSClientConfig: tlsConfig, Protocols: p, DisableCompression: true,
			MaxConnsPerHost: 3, MaxIdleConnsPerHost: 3,
			DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
				if address != target || !l.allow() {
					return nil, invalid
				}
				return (&net.Dialer{}).DialContext(ctx, "tcp4", target)
			}}
		if protocol == "h2" {
			t.MaxConnsPerHost = 1
		}
		c.Transport = t
		r.close = func() error { t.CloseIdleConnections(); return nil }
	}
	return r, nil
}

func (r *lane) get(ctx context.Context, suffix string) (io.ReadCloser, error) {
	req, err := http.NewRequestWithContext(ctx, "GET", r.base+suffix, nil)
	if err != nil {
		return nil, err
	}
	req.Host = fmt.Sprintf("transport-managed.localhost:%d", r.Port)
	req.Header.Set("Accept-Encoding", "identity")
	response, err := r.client.Do(req)
	if err != nil {
		return nil, err
	}
	s := response.TLS
	verified := s == nil && r.alpn == ""
	if r.alpn != "" && s != nil {
		verified = s.HandshakeComplete && !s.DidResume && len(s.VerifiedChains) > 0 &&
			s.NegotiatedProtocol == r.alpn && s.CurveID == tls.X25519MLKEM768 && s.Version == tls.VersionTLS13
	}
	major := map[string]int{"": 1, "http/1.1": 1, "h2": 2, "h3": 3}[r.alpn]
	if strings.HasPrefix(suffix, "events?") {
		media, _, err := mime.ParseMediaType(response.Header.Get("Content-Type"))
		verified = verified && err == nil && media == "text/event-stream"
	}
	if response.StatusCode != 200 || response.ProtoMajor != major || (major == 1 && response.ProtoMinor != 1) || !verified {
		response.Body.Close()
		return nil, invalid
	}
	return response.Body, nil
}

func (r *lane) read(ctx context.Context, suffix string, out any) error {
	body, err := r.get(ctx, suffix)
	if err != nil {
		return err
	}
	defer body.Close()
	b, err := io.ReadAll(io.LimitReader(body, 1025))
	if err != nil || len(b) > 1024 {
		return invalid
	}
	return json.Unmarshal(b, out)
}

func (r *lane) healthy(ctx context.Context) bool {
	var h struct {
		OK  bool
		PID int
	}
	return r.read(ctx, "health", &h) == nil && h.OK && h.PID == r.Child
}

type probe struct {
	State    string `json:"state"`
	Count    int    `json:"event_count"`
	Observed int64  `json:"observed_ns"`
}

func (p probe) aborted() bool {
	return p.State == "cancelled" && p.Count > 0 && p.Count < 200 && p.Observed > 0
}

func frame(index int) string {
	return fmt.Sprintf("data: {\"index\": %d, \"payload\": \"\"}\n\n", index)
}

func intact(reader io.Reader) bool {
	var want bytes.Buffer
	for j := 1; j < 8; j++ {
		want.WriteString(frame(j))
	}
	data, err := io.ReadAll(io.LimitReader(reader, int64(want.Len()+1)))
	return err == nil && bytes.Equal(data, want.Bytes())
}

func (r *lane) start(ctx context.Context, name string, n, interval int) (io.ReadCloser, error) {
	stream, err := r.get(ctx, fmt.Sprintf("events?count=%d&interval_ms=%d&event_bytes=0&probe=%s", n, interval, name))
	if err != nil {
		return nil, err
	}
	buf := make([]byte, len(frame(0)))
	if _, err = io.ReadFull(stream, buf); err != nil || string(buf) != frame(0) {
		stream.Close()
		return nil, invalid
	}
	return stream, nil
}

type observation struct {
	PollElapsedNS int64 `json:"poll_elapsed_ns,omitempty"`
	UpperNS       int64 `json:"upper_ns"`
	Polls         int   `json:"polls"`
	Events        int   `json:"events"`
	SiblingLater  bool  `json:"sibling_later"`
}

func (r *lane) trial(ctx context.Context, j int) (o observation, reason string) {
	n := fmt.Sprint(j)
	target, cancel := context.WithCancel(ctx)
	defer cancel()
	a, err := r.start(target, "abort-"+n, 200, 25)
	if err != nil {
		return o, "target"
	}
	defer a.Close()
	b, err := r.start(ctx, "sibling-"+n, 8, 15)
	if err != nil {
		return o, "sibling"
	}
	defer b.Close()
	var s, p, previous probe
	if r.read(ctx, "probe/abort-"+n, &previous) != nil || previous.State != "streaming" ||
		previous.Count < 1 || previous.Count >= 200 || previous.Observed <= 0 {
		return o, "inactive"
	}
	sibling := "probe/sibling-" + n
	if r.read(ctx, sibling, &s) != nil || s.State != "streaming" || s.Count < 1 || s.Count >= 8 || s.Observed <= 0 {
		return o, "overlap"
	}
	begin := time.Now()
	cancel()
	_ = a.Close()
	for {
		o.Polls++
		if r.read(ctx, "probe/abort-"+n, &p) != nil {
			return o, "probe"
		}
		if p.aborted() {
			break
		}
		if p.State != "streaming" || o.Polls >= 500 || time.Since(begin) > 5*time.Second {
			o.PollElapsedNS = time.Since(begin).Nanoseconds()
			o.Events = p.Count
			return o, "timeout"
		}
		time.Sleep(time.Millisecond)
	}
	o.UpperNS = time.Since(begin).Nanoseconds()
	o.Events = p.Count
	if p.Observed <= s.Observed || p.Observed <= previous.Observed || p.Count < previous.Count {
		return o, "ordering"
	}
	if !intact(b) {
		return o, "integrity"
	}
	var final probe
	if r.read(ctx, sibling, &final) != nil || final.State != "completed" || final.Count != 8 || final.Observed <= s.Observed {
		return o, "completion"
	}
	o.SiblingLater = final.Observed > p.Observed
	if !r.healthy(ctx) {
		return o, "continuity"
	}
	if (r.alpn == "h2" || r.alpn == "h3") && r.path.attempts.Load() != 1 {
		return o, "connection"
	}
	return o, ""
}

type report struct {
	Failed       *observation  `json:"failed,omitempty"`
	Reason       string        `json:"reason"`
	Observations []observation `json:"observations"`
	Connections  int64         `json:"connections"`
	Denied       int64         `json:"denied"`
	ReconnectNS  int64         `json:"reconnect_ns"`
}

func (i input) run(ctx context.Context, result *report) string {
	l := new(link)
	r, err := i.open(l)
	if err != nil {
		return "setup"
	}
	defer r.close()
	if !r.healthy(ctx) {
		return "initial"
	}
	for j := 0; j < i.Samples; j++ {
		row, reason := r.trial(ctx, j)
		if reason != "" {
			result.Failed = &row
			result.Connections = l.attempts.Load()
			return reason
		}
		result.Observations = append(result.Observations, row)
	}
	l.blocked.Store(true)
	if r.close() != nil {
		return "close"
	}
	result.Connections = l.attempts.Load()
	newClient, err := i.open(l)
	if err != nil {
		return "fresh"
	}
	defer newClient.close()
	if newClient.healthy(ctx) || l.denied.Load() < 1 || l.attempts.Load() != result.Connections {
		return "gate"
	}
	result.Denied = l.denied.Load()
	begin := time.Now()
	l.blocked.Store(false)
	if !newClient.healthy(ctx) || l.attempts.Load() != result.Connections+1 {
		return "restore"
	}
	result.ReconnectNS = time.Since(begin).Nanoseconds()
	return ""
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "--h3-reconnect" {
		if !reconnect(os.Stdin, os.Stdout) {
			os.Exit(1)
		}
		return
	}
	var i input
	result := report{Reason: "input", Observations: []observation{}}
	raw, err := io.ReadAll(io.LimitReader(os.Stdin, 8193))
	if err == nil && len(raw) <= 8192 && json.Unmarshal(raw, &i) == nil {
		ctx, cancel := context.WithTimeout(context.Background(), 75*time.Second)
		result.Reason = i.run(ctx, &result)
		cancel()
	}
	if json.NewEncoder(os.Stdout).Encode(result) != nil || result.Reason != "" {
		os.Exit(1)
	}
}
