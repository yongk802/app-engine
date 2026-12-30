package main

import (
	"context"
	"io"
	"net/http"
	"strings"
	"testing"
)

type fake func(*http.Request) (*http.Response, error)

func (f fake) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestLiveSequence(t *testing.T) {
	for _, failure := range []string{"", "target", "inactive", "overlap", "ordering", "timeout", "continuity"} {
		i := fixture()
		l, err := i.open(new(link))
		if err != nil {
			t.Fatal(err)
		}
		var target context.Context
		sibling := 0
		l.client.Transport = fake(func(r *http.Request) (*http.Response, error) {
			var data string
			switch {
			case strings.Contains(r.URL.RawQuery, "probe=abort-"):
				target = r.Context()
				data = frame(0)
			case strings.Contains(r.URL.RawQuery, "probe=sibling-"):
				for j := 0; j < 8; j++ {
					data += frame(j)
				}
			case strings.Contains(r.URL.Path, "probe/abort"):
				data = `{"state":"streaming","observed_ns":10,"event_count":2}`
				if target.Err() != nil || failure == "inactive" {
					data = `{"state":"cancelled","observed_ns":12,"event_count":2}`
					if failure == "ordering" {
						data = `{"state":"cancelled","observed_ns":10,"event_count":2}`
					}
					if failure == "timeout" {
						data = `{"state":"completed","observed_ns":14,"event_count":200}`
					}
				}
			case strings.Contains(r.URL.Path, "probe/sibling"):
				sibling++
				data = `{"state":"streaming","observed_ns":11,"event_count":1}`
				if sibling == 2 || failure == "overlap" {
					data = `{"state":"completed","observed_ns":13,"event_count":8}`
				}
			case strings.HasSuffix(r.URL.Path, "/health"):
				data = `{"ok":true,"pid":12}`
				if failure == "continuity" {
					data = `{"ok":true,"pid":13}`
				}
			default:
				t.Fatal("unknown request")
			}
			header := make(http.Header)
			if failure != "target" {
				header.Set("Content-Type", "text/event-stream; charset=utf-8")
			}
			return &http.Response{StatusCode: 200, Header: header, ProtoMajor: 1, ProtoMinor: 1, Body: io.NopCloser(strings.NewReader(data))}, nil
		})
		obs, why := l.trial(context.Background(), 0)
		if failure == "timeout" && (obs.Events != 200 || obs.UpperNS != 0) {
			t.Fatal("missing last producer count")
		}
		if why != failure || (why == "" && (!obs.SiblingLater || obs.Events != 2 || obs.Polls != 1 || obs.UpperNS < 1)) {
			t.Fatalf("%q: %v / %q", failure, obs, why)
		}
	}
}

func fixture() input {
	return input{Profile: "direct", Session: strings.Repeat("b", 32), Port: 8000, Child: 12, Samples: 2}
}

func TestConfinedInput(t *testing.T) {
	if err := fixture().check(); err != nil {
		t.Fatal(err)
	}
	for _, change := range []func(*input){
		func(i *input) { i.Port = 80 }, func(i *input) { i.Port = 65536 },
		func(i *input) { i.Session += "/../" }, func(i *input) { i.Profile = "edge-h3" },
		func(i *input) { i.Samples = 199 }, func(i *input) { i.Root = "untrusted" },
		func(i *input) { i.Profile = "unknown" }, func(i *input) { i.Child = 0 },
	} {
		i := fixture()
		change(&i)
		if i.check() == nil {
			t.Fatal("invalid configuration accepted")
		}
	}
}

func TestProbeTransitions(t *testing.T) {
	valid := probe{State: "cancelled", Count: 1, Observed: 18}
	if !valid.aborted() {
		t.Fatal("proper cancellation not recognized")
	}
	for _, broken := range []probe{
		{"completed", 200, 2}, {"streaming", 1, 4}, {"cancelled", 0, 5},
		{"cancelled", 200, 3}, {"cancelled", 3, 0},
	} {
		if broken.aborted() {
			t.Fatal("invalid cancellation counted")
		}
	}
}

func TestSiblingIntegrity(t *testing.T) {
	body := ""
	for j := 1; j < 8; j++ {
		body += frame(j)
	}
	if !intact(strings.NewReader(body)) {
		t.Fatal("valid remainder rejected")
	}
	for _, other := range []string{body[:len(body)-1], body + "!", frame(0) + body, strings.Replace(body, frame(2), frame(4), 1)} {
		if intact(strings.NewReader(other)) {
			t.Fatal("corrupt sibling accepted")
		}
	}
}
