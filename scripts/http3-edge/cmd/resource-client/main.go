// resource-client offers a fixed workload to the isolated App Engine lab.
package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"os"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

type lane struct {
	Name, Cookie, Path, AlternatePath string
	Protocol                          int
	client, alternateClient           *http.Client
}

type config struct {
	Repetition   int
	WideReceiver bool
	Origin       string
	Lanes        []lane
	Extra        []lane
}

type event struct {
	Lane           string  `json:"lane"`
	Operation      string  `json:"op"`
	Start          float64 `json:"start_s"`
	End            float64 `json:"end_s"`
	First          float64 `json:"first_event_s,omitempty"`
	Status         int     `json:"status,omitempty"`
	Protocol       int     `json:"protocol,omitempty"`
	Group          string  `json:"group,omitempty"`
	ALPN           string  `json:"alpn,omitempty"`
	Reused         *bool   `json:"connection_reused,omitempty"`
	ClientEndpoint int     `json:"connection_local_port,omitempty"`
	Outcome        string  `json:"outcome"`
	RefusalCode    string  `json:"refusal_code,omitempty"`
}

type run struct {
	origin string
	start  time.Time
	out    *json.Encoder
	lock   sync.Mutex
}

var upload = bytes.Repeat([]byte{0xa5}, 1024*1024)
var uploadDigest = fmt.Sprintf("%x", sha256.Sum256(upload))
var sessionPath = regexp.MustCompile(`^/api/app-engine/sessions/[A-Za-z0-9_-]{1,128}/proxy/$`)

func (r *run) seconds() float64 { return time.Since(r.start).Seconds() }

func (r *run) emit(result event) {
	r.lock.Lock()
	defer r.lock.Unlock()
	if err := r.out.Encode(result); err != nil {
		fmt.Fprintln(os.Stderr, "could not save an observation")
		os.Exit(2)
	}
}

func (r *run) perform(parent context.Context, l lane, op string, ready chan<- event) (result event) {
	result = event{Lane: l.Name, Operation: op, Start: r.seconds(), Outcome: "ok"}
	defer func() {
		result.End = r.seconds()
		r.emit(result)
	}()
	method, suffix := http.MethodGet, "short"
	var body io.Reader
	switch op {
	case "sse":
		suffix = "events?count=24&interval_ms=40&event_bytes=8192"
	case "capacity_hold":
		suffix = "events?count=30&interval_ms=200&event_bytes=8192"
	case "capacity_extra":
		suffix = "events?count=2&interval_ms=40&event_bytes=8192"
	case "upload":
		method, suffix, body = http.MethodPost, "upload", bytes.NewReader(upload)
	}
	ctx, cancel := context.WithTimeout(parent, 12*time.Second)
	defer cancel()
	var traceCount atomic.Int32
	var localPort atomic.Int32
	ctx = httptrace.WithClientTrace(ctx, &httptrace.ClientTrace{GotConn: func(info httptrace.GotConnInfo) {
		if info.Reused {
			traceCount.Store(2)
		} else {
			traceCount.Store(1)
		}
		switch address := info.Conn.LocalAddr().(type) {
		case *net.UDPAddr:
			localPort.Store(int32(address.Port))
		case *net.TCPAddr:
			localPort.Store(int32(address.Port))
		}
	}})
	request, err := http.NewRequestWithContext(ctx, method, r.origin+l.Path+suffix, body)
	if err != nil {
		result.Outcome = "request"
		return
	}
	request.AddCookie(&http.Cookie{Name: "app_engine_session", Value: l.Cookie})
	request.Header.Set("Accept-Encoding", "identity")
	if op == "upload" {
		request.Header.Set("Content-Type", "application/octet-stream")
	}
	response, err := l.client.Do(request)
	if value := traceCount.Load(); value != 0 {
		reused := value == 2
		result.Reused = &reused
		result.ClientEndpoint = int(localPort.Load())
	}
	if err != nil {
		result.Outcome = "transport"
		if errors.Is(err, context.DeadlineExceeded) {
			result.Outcome = "timeout"
		}
		return
	}
	defer response.Body.Close()
	result.Status, result.Protocol = response.StatusCode, response.ProtoMajor
	if response.TLS != nil {
		result.Group, result.ALPN = response.TLS.CurveID.String(), response.TLS.NegotiatedProtocol
	}
	if result.Protocol != l.Protocol || response.TLS == nil ||
		response.TLS.Version != tls.VersionTLS13 || response.TLS.CurveID != tls.X25519MLKEM768 ||
		len(response.TLS.VerifiedChains) == 0 {
		result.Outcome = "negotiation"
		return
	}
	if result.Status != http.StatusOK {
		result.Outcome = "status"
		if op == "capacity_extra" && result.Status == http.StatusTooManyRequests {
			var receipt struct {
				Detail struct{ Code string }
			}
			if json.NewDecoder(io.LimitReader(response.Body, 4096)).Decode(&receipt) == nil &&
				receipt.Detail.Code == "identity_concurrency_limit" {
				result.Outcome, result.RefusalCode = "refused", receipt.Detail.Code
			}
		}
		return
	}
	switch op {
	case "sse", "capacity_hold", "capacity_extra":
		if !strings.HasPrefix(response.Header.Get("Content-Type"), "text/event-stream") {
			result.Outcome = "media_type"
			return
		}
		count := 24
		if op == "capacity_hold" {
			count = 30
		}
		if op == "capacity_extra" {
			count = 2
		}
		observeStream(r, response.Body, count, &result, ready)
	case "upload":
		var receipt struct {
			Bytes  int    `json:"bytes"`
			SHA256 string `json:"sha256"`
		}
		if json.NewDecoder(io.LimitReader(response.Body, 4096)).Decode(&receipt) != nil ||
			receipt.Bytes != len(upload) || receipt.SHA256 != uploadDigest {
			result.Outcome = "upload_integrity"
		}
	default:
		var receipt struct{ OK bool }
		if json.NewDecoder(io.LimitReader(response.Body, 4096)).Decode(&receipt) != nil || !receipt.OK {
			result.Outcome = "short_integrity"
		}
	}
	return
}

func observeStream(r *run, body io.Reader, count int, result *event, ready chan<- event) {
	scanner := bufio.NewScanner(body)
	index := 0
	for scanner.Scan() {
		line := scanner.Bytes()
		if len(line) == 0 {
			continue
		}
		payload, found := bytes.CutPrefix(line, []byte("data: "))
		var frame struct {
			Index   int
			Payload string
		}
		if !found || json.Unmarshal(payload, &frame) != nil ||
			frame.Index != index || len(frame.Payload) != 8192 ||
			strings.Trim(frame.Payload, "x") != "" {
			result.Outcome = "stream_integrity"
			return
		}
		if index == 0 {
			result.First = r.seconds()
			if ready != nil {
				ready <- *result
			}
		}
		index++
	}
	if scanner.Err() != nil || index != count {
		result.Outcome = "stream_incomplete"
	}
}

func (r *run) sustained(l lane, duration time.Duration) {
	var workers sync.WaitGroup
	for range 8 {
		workers.Go(func() {
			for r.seconds() < duration.Seconds() {
				r.perform(context.Background(), l, "sse", nil)
			}
		})
	}
	workers.Go(func() { r.schedule(l, duration, 100*time.Millisecond, "short", 6) })
	workers.Go(func() { r.schedule(l, duration, 5*time.Second, "upload", 1) })
	workers.Wait()
}

func (r *run) schedule(l lane, duration, interval time.Duration, op string, maxPending int) {
	var running sync.WaitGroup
	defer running.Wait()
	slots := make(chan struct{}, maxPending)
	for offset := interval; offset <= duration; offset += interval {
		target := r.start.Add(offset)
		time.Sleep(time.Until(target))
		now := r.seconds()
		if time.Since(target) >= interval {
			r.emit(event{Lane: l.Name, Operation: op, Start: offset.Seconds(), End: now, Outcome: "schedule_miss"})
			continue
		}
		select {
		case slots <- struct{}{}:
			running.Go(func() {
				defer func() { <-slots }()
				r.perform(context.Background(), l, op, nil)
			})
		default:
			r.emit(event{Lane: l.Name, Operation: op, Start: offset.Seconds(), End: now, Outcome: "client_queue_full"})
		}
	}
}

// Keep the signed identity and lease while selecting a client transport.
func (l lane) via(transport lane) lane {
	l.Protocol, l.client, l.alternateClient = transport.Protocol, transport.client, transport.alternateClient
	return l
}

func (r *run) capacity(subject, other lane, mixed bool) {
	var group sync.WaitGroup
	first := make(chan event, 16)
	for index := range 16 {
		hold := subject
		if mixed && index >= 8 {
			hold = hold.via(other)
		}
		group.Go(func() { r.perform(context.Background(), hold, "capacity_hold", first) })
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	for range 16 {
		select {
		case <-first:
		case <-ctx.Done():
			r.emit(event{Lane: subject.Name, Operation: "capacity_setup", Outcome: "holds_not_ready"})
			group.Wait()
			return
		}
	}

	// Use a separate managed lease owned by the same signed identity.
	extra := subject
	extra.Path = subject.AlternatePath
	// Use a new connection so a full stream window cannot queue the
	// identity probe before it reaches the managed admission policy.
	extra.client = subject.alternateClient
	r.perform(context.Background(), extra, "capacity_extra", nil)
	if mixed {
		extraTCP := extra.via(other)
		extraTCP.client = other.alternateClient
		r.perform(context.Background(), extraTCP, "capacity_extra", nil)
	}
	allowed := other.via(subject)
	allowed.client = subject.alternateClient
	r.perform(context.Background(), allowed, "capacity_other", nil)
	group.Wait()
	r.perform(context.Background(), extra, "capacity_recovery", nil)
}

func main() {
	mode := flag.String("mode", "sustained", "sustained, capacity-h3, capacity-h2 or capacity-mixed")
	duration := flag.Duration("duration", 35*time.Minute, "total warm-up and measured duration")
	incumbent := flag.Bool("incumbent", false, "use two independent HTTP/2 lanes")
	lossEvery := flag.Uint64("loss-every", 0, "drop every Nth QUIC datagram in each direction, loopback only")
	flag.Parse()
	if err := execute(*mode, *duration, *incumbent, *lossEvery); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func newClient(protocol int, slow bool, loss *labDatagrams) (*http.Client, func()) {
	tlsConfig := &tls.Config{
		MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
		CurvePreferences: []tls.CurveID{tls.X25519MLKEM768},
	}
	client := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
	if protocol == 3 {
		transport := &http3.Transport{TLSClientConfig: tlsConfig, DisableCompression: true}
		if slow {
			transport.QUICConfig = &quic.Config{
				InitialStreamReceiveWindow: 32 << 10, MaxStreamReceiveWindow: 32 << 10,
				InitialConnectionReceiveWindow: 256 << 10, MaxConnectionReceiveWindow: 256 << 10,
			}
		}
		client.Transport = transport
		if loss != nil {
			return client, loss.configure(transport)
		}
		return client, func() { _ = transport.Close() }
	}
	transport := &http.Transport{TLSClientConfig: tlsConfig, ForceAttemptHTTP2: true,
		MaxConnsPerHost: 1, MaxIdleConnsPerHost: 1, DisableCompression: true,
		HTTP2: &http.HTTP2Config{StrictMaxConcurrentRequests: true}}
	if slow {
		transport.HTTP2.MaxReceiveBufferPerStream = 32 << 10
		transport.HTTP2.MaxReceiveBufferPerConnection = 256 << 10
	}
	client.Transport = transport
	return client, transport.CloseIdleConnections
}

func execute(mode string, duration time.Duration, incumbent bool, lossEvery uint64) error {
	var loss *labDatagrams
	if lossEvery != 0 {
		if lossEvery < 200 || incumbent || (mode != "sustained" && mode != "pressure-h3" && mode != "pressure-aggregate" && mode != "pressure-duplex" && mode != "pressure-saturation" && mode != "pressure-inline" && mode != "pressure-pipe") {
			return errors.New("invalid isolated QUIC impairment")
		}
		loss = &labDatagrams{every: lossEvery}
		defer loss.report()
	}
	if incumbent && mode != "sustained" && mode != "pressure-h2" {
		return errors.New("the incumbent only supports sustained and HTTP/2 pressure runs")
	}
	var cfg config
	if json.NewDecoder(io.LimitReader(os.Stdin, 8192)).Decode(&cfg) != nil || len(cfg.Lanes) != 2 {
		return errors.New("invalid lab input")
	}
	origin, err := url.Parse(cfg.Origin)
	if err != nil || origin.Scheme != "https" || origin.Host != origin.Hostname() ||
		origin.Path != "" || origin.RawQuery != "" || origin.Fragment != "" || origin.User != nil {
		return errors.New("invalid lab origin")
	}
	addresses, err := net.LookupIP(origin.Hostname())
	if err != nil || len(addresses) == 0 {
		return errors.New("lab origin did not resolve")
	}
	for _, ip := range addresses {
		if !ip.Equal(net.IPv4(127, 0, 0, 1)) {
			return errors.New("lab origin is not isolated IPv4 loopback")
		}
	}
	expectedNames, expectedProtocols := [2]string{"h3", "h2"}, [2]int{3, 2}
	if incumbent {
		expectedNames, expectedProtocols = [2]string{"h2-owner", "h2-player"}, [2]int{2, 2}
	}
	for i := range cfg.Lanes {
		l := &cfg.Lanes[i]
		if l.Name != expectedNames[i] || l.Protocol != expectedProtocols[i] ||
			l.Cookie == "" || !sessionPath.MatchString(l.Path) {
			return errors.New("invalid authenticated lane")
		}
		if strings.HasPrefix(mode, "capacity-") && (!sessionPath.MatchString(l.AlternatePath) || l.AlternatePath == l.Path) {
			return errors.New("capacity requires a distinct lease for each signed identity")
		}
		var closeClient func()
		l.client, closeClient = newClient(l.Protocol, strings.HasPrefix(mode, "pressure-"), loss)
		defer closeClient()
		if cfg.WideReceiver {
			if err := widenReceiver(l.client, mode); err != nil {
				return err
			}
		}
		if strings.HasPrefix(mode, "capacity-") {
			l.alternateClient, closeClient = newClient(l.Protocol, false, nil)
			defer closeClient()
		}
	}
	r := run{origin: cfg.Origin, start: time.Now(), out: json.NewEncoder(os.Stdout)}
	switch mode {
	case "sustained":
		if duration <= 0 || duration > 35*time.Minute {
			return errors.New("invalid lab duration")
		}
		var lanes sync.WaitGroup
		for _, l := range cfg.Lanes {
			lanes.Go(func() { r.sustained(l, duration) })
		}
		lanes.Wait()
	case "capacity-h3":
		r.capacity(cfg.Lanes[0], cfg.Lanes[1], false)
	case "capacity-h2":
		r.capacity(cfg.Lanes[1], cfg.Lanes[0], false)
	case "capacity-mixed":
		r.capacity(cfg.Lanes[0], cfg.Lanes[1], true)
	case "pressure-saturation":
		return r.saturate(append(cfg.Lanes, cfg.Extra...), loss)
	case "pressure-duplex":
		return r.duplexPressure(cfg.Lanes)
	case "pressure-inline", "pressure-pipe":
		return r.eager(cfg.Lanes, strings.TrimPrefix(mode, "pressure-"), cfg.WideReceiver)
	case "pressure-aggregate":
		return r.aggregatePressure(cfg.Lanes)
	case "pressure-h3":
		return r.pressure(cfg.Lanes[0], cfg.Repetition)
	case "pressure-h2":
		return r.pressure(cfg.Lanes[1], cfg.Repetition)
	default:
		return errors.New("invalid lab mode")
	}
	return nil
}
