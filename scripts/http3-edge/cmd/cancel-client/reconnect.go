package main

// Optional Q-R03 client. Only the owner over stdin can request a QUIC
// connection close and then restore the client's own local dial permission.

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sync/atomic"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

const events = 24

type reconnectInput struct {
	input
	Probe string
}

func (i reconnectInput) valid() bool {
	return i.Profile == "edge-h3" && i.Samples == 2 && i.check() == nil &&
		i.Probe != i.Session && session.MatchString(i.Probe)
}

type connection interface {
	Context() context.Context
	CloseWithError(quic.ApplicationErrorCode, string) error
}

func localClose(err error) bool {
	var app *quic.ApplicationError
	var h3 *http3.Error
	return errors.As(err, &app) && !app.Remote && app.ErrorCode == quic.ApplicationErrorCode(http3.ErrCodeNoError) ||
		errors.As(err, &h3) && !h3.Remote && h3.ErrorCode == http3.ErrCodeNoError
}

// start has already verified the first complete event. Keep reading while
// the independent controller checks the producer and orders the close.
// No request-context cancellation or Body.Close may stand in for QUIC loss.
func interrupt(ctx context.Context, body io.ReadCloser, conn connection, cut func() bool) (int, bool) {
	var want bytes.Buffer
	for j := 1; j < events; j++ {
		want.WriteString(frame(j))
	}
	var data []byte
	var readErr error
	reading, done := make(chan struct{}), make(chan struct{})
	go func() {
		close(reading)
		data, readErr = io.ReadAll(io.LimitReader(body, int64(want.Len()+1)))
		close(done)
	}()
	defer func() {
		_ = body.Close()
		select {
		case <-done:
		case <-ctx.Done():
		}
	}()
	<-reading
	if !cut() || conn.Context().Err() != nil || ctx.Err() != nil {
		return 0, false
	}
	select {
	case <-done:
		return 0, false
	default:
	}
	if conn.CloseWithError(quic.ApplicationErrorCode(http3.ErrCodeNoError), "") != nil {
		return 0, false
	}
	select {
	case <-conn.Context().Done():
	case <-ctx.Done():
		return 0, false
	}
	select {
	case <-done:
		if ctx.Err() != nil || !localClose(context.Cause(conn.Context())) || !localClose(readErr) ||
			len(data) >= want.Len() || !bytes.HasPrefix(want.Bytes(), data) {
			return 0, false
		}
		return len(frame(0)) + len(data), true
	case <-ctx.Done():
		return 0, false
	}
}

func refused(ctx context.Context, r *lane) bool {
	body, err := r.get(ctx, "health")
	if err == nil {
		body.Close()
	}
	return errors.Is(err, invalid) && r.path.blocked.Load() && r.path.denied.Load() == 1 && r.path.attempts.Load() == 1
}

func restored(ctx context.Context, r *lane) (int, bool) {
	body, err := r.get(ctx, "health")
	if err != nil {
		return 0, false
	}
	defer body.Close()
	got, err := io.ReadAll(io.LimitReader(body, 129))
	want := fmt.Sprintf("{\"ok\":true,\"pid\":%d}", r.Child)
	return len(got), err == nil && string(got) == want && !r.path.blocked.Load() &&
		r.path.denied.Load() == 1 && r.path.attempts.Load() == 2
}

func (i reconnectInput) stream(ctx context.Context, l *link, cut func() bool) (int, bool) {
	r, err := i.open(l)
	if err != nil {
		return 0, false
	}
	defer r.close()
	// Retain exactly the connection created by the ordinary verified lane.
	t := r.client.Transport.(*http3.Transport)
	dial := t.Dial
	var first atomic.Pointer[quic.Conn]
	t.Dial = func(ctx context.Context, addr string, trust *tls.Config, cfg *quic.Config) (*quic.Conn, error) {
		conn, err := dial(ctx, addr, trust, cfg)
		if err == nil && !first.CompareAndSwap(nil, conn) {
			_ = conn.CloseWithError(0, "")
			return nil, invalid
		}
		return conn, err
	}
	body, err := r.start(ctx, i.Probe, events, 40)
	if err != nil {
		return 0, false
	}
	if first.Load() == nil || l.attempts.Load() != 1 {
		body.Close()
		return 0, false
	}
	return interrupt(ctx, body, first.Load(), cut)
}

// Three private inputs and four small count-only outputs. The scanner has
// space for every input even on early exit. The command process also has
// an independent bounded lifetime in the controller.
func reconnect(in io.Reader, out io.Writer) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	lines := make(chan string, 3)
	go func() {
		defer close(lines)
		scanner := bufio.NewScanner(io.LimitReader(in, 8192))
		for j := 0; j < 3 && scanner.Scan(); j++ {
			lines <- scanner.Text()
		}
	}()
	next := func() string {
		select {
		case line := <-lines:
			return line
		case <-ctx.Done():
			return ""
		}
	}
	var i reconnectInput
	if json.Unmarshal([]byte(next()), &i) != nil || !i.valid() {
		return false
	}
	l := new(link)
	send := json.NewEncoder(out).Encode
	n, ok := i.stream(ctx, l, func() bool {
		if send(map[string]int{"first": len(frame(0))}) != nil || next() != "cut" {
			return false
		}
		l.blocked.Store(true)
		return true
	})
	if !ok || send(map[string]int{"lost": n}) != nil {
		return false
	}
	fresh, err := i.open(l)
	if err != nil {
		return false
	}
	if !refused(ctx, fresh) || send(map[string]int64{"denied": l.denied.Load()}) != nil || next() != "restore" {
		fresh.close()
		return false
	}
	l.blocked.Store(false)
	length, ok := restored(ctx, fresh)
	return fresh.close() == nil && ok && ctx.Err() == nil &&
		send(map[string]int64{"connections": l.attempts.Load(), "health": int64(length)}) == nil
}
