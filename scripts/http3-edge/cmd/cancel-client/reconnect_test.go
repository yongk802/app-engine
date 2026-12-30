package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"testing"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

func TestReconnectOnlyUsesOnePrivateH3Session(t *testing.T) {
	var in reconnectInput
	data := []byte("{\"profile\":\"edge-h3\",\"samples\":2,\"port\":42000,\"session\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",\"probe\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\",\"child\":222,\"root\":\"synthetic\"}")
	if json.Unmarshal(data, &in) != nil || !in.valid() {
		t.Fatal("fixture refused")
	}
	for _, change := range []func(*reconnectInput){
		func(r *reconnectInput) { r.Port = 80 },
		func(r *reconnectInput) { r.Profile = "edge-h2" },
		func(r *reconnectInput) { r.Samples = 40 },
		func(r *reconnectInput) { r.Root = "" },
		func(r *reconnectInput) { r.Session = "" },
		func(r *reconnectInput) { r.Probe = "" },
		func(r *reconnectInput) { r.Probe = r.Session },
	} {
		copy := in
		change(&copy)
		if copy.valid() {
			t.Fatal("accepted wrong scope")
		}
	}
}

type ownedConn struct {
	ctx     context.Context
	stop    context.CancelCauseFunc
	writer  *io.PipeWriter
	cause   error
	bodyErr error
	closed  int
}

func (c *ownedConn) CloseWithError(code quic.ApplicationErrorCode, reason string) error {
	c.closed++
	if code != quic.ApplicationErrorCode(http3.ErrCodeNoError) || reason != "" {
		return invalid
	}
	c.stop(c.cause)
	return c.writer.CloseWithError(c.bodyErr)
}

func (c *ownedConn) Context() context.Context { return c.ctx }

func TestActiveCloseRequiresOwnConnectionErrorAndExactPartialBody(t *testing.T) {
	for _, variant := range []string{"local", "h3", "remote", "timeout", "eof", "full", "wrong", "unrequested"} {
		t.Run(variant, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), time.Second)
			defer cancel()
			reader, writer := io.Pipe()
			defer writer.Close()
			connCtx, stop := context.WithCancelCause(ctx)
			defer stop(context.Canceled)
			local := &quic.ApplicationError{ErrorCode: quic.ApplicationErrorCode(http3.ErrCodeNoError)}
			c := &ownedConn{ctx: connCtx, stop: stop, writer: writer, cause: local, bodyErr: local}
			data := frame(1) + "data: "
			switch variant {
			case "remote":
				c.cause = &quic.ApplicationError{ErrorCode: local.ErrorCode, Remote: true}
			case "h3":
				c.bodyErr = &http3.Error{ErrorCode: http3.ErrCodeNoError}
			case "timeout":
				c.bodyErr = context.DeadlineExceeded
			case "eof":
				c.bodyErr = io.EOF
			case "full":
				data = ""
				for i := 1; i < 24; i++ {
					data += frame(i)
				}
			case "wrong":
				data = "unrelated"
			}
			n, ok := interrupt(ctx, reader, c, func() bool {
				// The writer can complete only when the body reader is active.
				_, err := writer.Write([]byte(data))
				return err == nil && variant != "unrequested"
			})
			want := variant == "local" || variant == "h3"
			if ok != want || ok && (c.closed != 1 || n != len(frame(0))+len(data)) {
				t.Fatalf("invalid active-close evidence %t %d", ok, n)
			}
		})
	}
}

func TestReconnectionDialEvidenceRejectsOtherFailuresAndRetries(t *testing.T) {
	for _, variant := range []string{"gate", "timeout", "retry", "wrong child", "extra body"} {
		l := new(link)
		l.attempts.Store(1)
		l.blocked.Store(true)
		i := fixture()
		r, err := i.open(l)
		if err != nil {
			t.Fatal(err)
		}
		r.client.Transport = fixtureTransport(variant, l)
		ok := refused(context.Background(), r)
		if ok != (variant != "timeout" && variant != "retry") {
			t.Fatal("unexpected denial result")
		}
		l.blocked.Store(false)
		length, ok := restored(context.Background(), r)
		if ok != (variant != "wrong child" && variant != "extra body" && variant != "retry") || ok && length != 20 {
			t.Fatalf("unexpected recovery result %s %d %t", variant, length, ok)
		}
	}
}

func fixtureTransport(variant string, l *link) fake {
	return func(*http.Request) (*http.Response, error) {
		if !l.allow() {
			if variant == "timeout" {
				return nil, errors.New("different failure")
			}
			if variant == "retry" {
				l.allow()
			}
			return nil, invalid
		}
		b := []byte("{\"ok\":true,\"pid\":12}")
		if variant == "wrong child" {
			b = []byte("{\"ok\":true,\"pid\":13}")
		}
		if variant == "extra body" {
			b = append(b, ' ')
		}
		return &http.Response{StatusCode: 200, ProtoMajor: 1, ProtoMinor: 1, Body: io.NopCloser(bytes.NewReader(b))}, nil
	}
}
