// Command cell-client measures one fixed loopback P01/P03 static cell.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"regexp"
	"sync"
	"sync/atomic"
	"time"
)

type profile struct {
	Protocol string `json:"protocol"`
	Mode     string `json:"mode"`
	Workload string `json:"workload"`
	Workers  int    `json:"workers"`
	Requests int    `json:"requests"`
}

type cell struct {
	profile
	ca, host, authority, target, url, alpn string
	payload                                []byte
}

var engineVersion = regexp.MustCompile(`^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$`)

func parse(args []string) (cell, bool) {
	var c cell
	var port int
	var version string
	f := flag.NewFlagSet("cell-client", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.IntVar(&port, "port", 0, "owned loopback port")
	f.StringVar(&c.ca, "ca", "", "lab CA PEM")
	f.StringVar(&c.Protocol, "protocol", "", "plain, h1 or h2")
	f.StringVar(&c.Mode, "mode", "", "warm or fresh")
	f.StringVar(&c.Workload, "workload", "", "small_json, large_json or file_download")
	f.IntVar(&c.Workers, "workers", 0, "worker count")
	f.IntVar(&c.Requests, "requests", 0, "total measured requests")
	f.StringVar(&version, "version", "", "expected identity version")
	if f.Parse(args) != nil || f.NArg() != 0 || port < 1024 || port > 65535 ||
		(c.Workers != 1 && c.Workers != 4 && c.Workers != 16) || c.Requests < c.Workers || c.Requests > 10000 ||
		(c.Mode != "warm" && c.Mode != "fresh") || (c.Protocol == "plain") != (c.ca == "") ||
		(c.Workload != "small_json" && version != "") {
		return cell{}, false
	}
	scheme := "https"
	switch c.Protocol {
	case "plain":
		scheme = "http"
	case "h1":
		c.alpn = "http/1.1"
	case "h2":
		c.alpn = "h2"
	case "h3":
		if !enableH3 {
			return cell{}, false
		}
		c.alpn = "h3"
	default:
		return cell{}, false
	}
	const size = 1 << 20
	var path string
	c.host = "transport-benchmark.localhost"
	switch c.Workload {
	case "small_json":
		if !engineVersion.MatchString(version) {
			return cell{}, false
		}
		c.host = "localhost"
		path = "/api/engine"
		c.payload = []byte(`{"name":"app-engine","version":"` + version + `"}`)
	case "large_json":
		path = "/apps/transport-benchmark/payload.json"
		c.payload = bytes.Repeat([]byte{'x'}, size)
		copy(c.payload, `{"data":"`)
		copy(c.payload[size-2:], `"}`)
	case "file_download":
		path = "/apps/transport-benchmark/download.bin"
		c.payload = bytes.Repeat([]byte{0xa5}, size)
	default:
		return cell{}, false
	}
	c.authority = fmt.Sprintf("%s:%d", c.host, port)
	c.url = scheme + "://" + c.authority + path
	c.target = fmt.Sprintf("127.0.0.1:%d", port)
	return c, true
}

func labRoots(path string) *x509.CertPool {
	f, err := os.Open(path)
	if err != nil {
		return nil
	}
	defer f.Close()
	const limit = 64 << 10
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() > limit {
		return nil
	}
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	roots := x509.NewCertPool()
	if err != nil || len(b) > limit || !roots.AppendCertsFromPEM(b) {
		return nil
	}
	return roots
}

type connection interface {
	http.RoundTripper
	CloseIdleConnections()
}

func (c cell) verifyTLS(state tls.ConnectionState) error {
	if c.alpn == "" || state.DidResume || len(state.VerifiedChains) == 0 ||
		state.ServerName != c.host || state.Version != tls.VersionTLS13 || state.CurveID != tls.X25519MLKEM768 ||
		state.NegotiatedProtocol != c.alpn || state.CipherSuite == 0 {
		return errors.New("unexpected TLS policy")
	}
	return nil
}

func (c cell) transport(roots *x509.CertPool, dial func(context.Context, string, string) (net.Conn, error)) *http.Transport {
	protocols := new(http.Protocols)
	protocols.SetHTTP1(c.Protocol != "h2")
	protocols.SetHTTP2(c.Protocol == "h2")
	// Only the first dial can reach a socket, even on a transport retry.
	var used atomic.Bool
	tr := &http.Transport{
		Protocols: protocols, DisableCompression: true, MaxConnsPerHost: 1, MaxIdleConnsPerHost: 1,
		MaxResponseHeaderBytes: 64 << 10, TLSHandshakeTimeout: timeout, ResponseHeaderTimeout: timeout,
		DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
			if network != "tcp" || address != c.authority || used.Swap(true) {
				return nil, errors.New("unexpected dial")
			}
			return dial(ctx, "tcp4", c.target)
		},
	}
	if c.alpn != "" {
		tr.TLSClientConfig = &tls.Config{
			RootCAs: roots, ServerName: c.host, MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13,
			NextProtos: []string{c.alpn}, CurvePreferences: []tls.CurveID{tls.X25519MLKEM768},
			// Reject an ALPN mismatch before any HTTP request can be sent.
			SessionTicketsDisabled: true, VerifyConnection: c.verifyTLS,
		}
	}
	return tr
}

type ready struct {
	Event  string `json:"event"`
	Primed int    `json:"primed"`
	Errors int    `json:"errors"`
}
type end struct {
	Event     string `json:"event"`
	ElapsedNS int64  `json:"elapsed_ns"`
	Successes int    `json:"successes"`
	Errors    int    `json:"errors"`
}
type result struct {
	end
	profile
	ExpectedBytes  int      `json:"expected_bytes"`
	ExpectedSHA256 string   `json:"expected_sha256"`
	Warmups        []sample `json:"warmups"`
	Samples        []sample `json:"samples"`
}

func awaitStart(ctx context.Context, in io.Reader) bool {
	done := make(chan bool, 1)
	go func() {
		var b [3]byte
		_, err := io.ReadFull(in, b[:])
		done <- err == nil && string(b[:]) == "go\n"
	}()
	select {
	case ok := <-done:
		return ok
	case <-ctx.Done():
		return false
	case <-time.After(30 * time.Second):
		return false
	}
}

func drive(ctx context.Context, c cell, in io.Reader, out io.Writer, open func() connection) bool {
	enc := json.NewEncoder(out)
	r := result{
		profile: c.profile, end: end{Event: "result"},
		ExpectedBytes: len(c.payload), ExpectedSHA256: fmt.Sprintf("%x", sha256.Sum256(c.payload)),
		Warmups: []sample{}, Samples: make([]sample, 0, c.Requests),
	}
	workers := make([]worker, c.Workers)
	for i := range workers {
		workers[i] = worker{cell: c, id: i, open: open}
		defer workers[i].close()
	}

	// Workers own disjoint slots, preserving the incumbent round-robin allocation.
	run := func(rows []sample, reuse bool) (int64, int) {
		var group sync.WaitGroup
		start := time.Now()
		for i := range workers {
			group.Go(func() {
				for j := i; j < len(rows); j += c.Workers {
					rows[j] = workers[i].measure(ctx, reuse)
				}
			})
		}
		group.Wait()
		elapsed := time.Since(start).Nanoseconds()
		failures := 0
		for i := range rows {
			if rows[i].Error != "" {
				failures++
			}
		}
		return elapsed, failures
	}

	a := ready{Event: "ready"}
	if c.Mode == "warm" {
		r.Warmups = make([]sample, c.Workers)
		_, a.Errors = run(r.Warmups, false)
		a.Primed = c.Workers - a.Errors
	}
	if enc.Encode(a) != nil {
		return false
	}
	if a.Errors != 0 {
		_ = enc.Encode(r)
		return false
	}
	r.Samples = r.Samples[:c.Requests]
	if !awaitStart(ctx, in) {
		_ = enc.Encode(map[string]string{"event": "error", "error": "start"})
		return false
	}
	r.ElapsedNS, r.Errors = run(r.Samples, c.Mode == "warm")
	r.Successes = c.Requests - r.Errors
	b := r.end
	b.Event = "end"
	return enc.Encode(b) == nil && enc.Encode(r) == nil && r.Errors == 0
}

func main() {
	// Suppress unsolicited peer strings, including standard transport diagnostics.
	log.SetOutput(io.Discard)
	c, ok := parse(os.Args[1:])
	var roots *x509.CertPool
	if ok && c.ca != "" {
		roots = labRoots(c.ca)
		ok = roots != nil
	}
	if !ok {
		fmt.Println(`{"event":"error","error":"input"}`)
		os.Exit(1)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Minute)
	d := &net.Dialer{Timeout: timeout}
	ok = drive(ctx, c, os.Stdin, os.Stdout, func() connection {
		if enableH3 && c.Protocol == "h3" {
			return openH3(c, roots)
		}
		return c.transport(roots, d.DialContext)
	})
	cancel()
	if !ok {
		os.Exit(1)
	}
}
