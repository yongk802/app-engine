package main

import (
	"context"
	"errors"
	"testing"
)

func TestCancellationSeparatesProducerAndConfirmation(t *testing.T) {
	for _, tc := range []struct {
		name, stage  string
		fail, expire bool
	}{
		{"observed", "confirmed", false, false},
		{"poll failure", "poll_error", true, false},
		{"unanswered poll", "poll_deadline", true, true},
		{"still streaming", "producer_pending", false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			var stats pressureObservation
			err := observeCancellation(ctx, &stats, func() (producerProbe, error) {
				if tc.expire {
					cancel()
				}
				if tc.fail {
					return producerProbe{}, errors.New("test")
				}
				if tc.expire {
					return producerProbe{State: "streaming"}, nil
				}
				return producerProbe{State: "cancelled", ObservedNS: 17}, nil
			})
			if stats.Stage != tc.stage || stats.Polls != 1 || (err == nil) != (tc.stage == "confirmed") {
				t.Fatalf("unexpected poll result %+v, %v", stats, err)
			}
			if (stats.AfterCancel.ObservedNS == 17) != (err == nil) {
				t.Fatal("missing or fabricated producer observation")
			}
		})
	}
}

func TestPressureLabelsCannotOverwritePriorProbes(t *testing.T) {
	seen := map[string]bool{}
	for _, protocol := range []string{"h2", "h3"} {
		for n := 0; n <= 64; n++ {
			name, err := pressureName(protocol, n)
			if err != nil || seen[name] || n == 0 && name != "resource-pressure-"+protocol {
				t.Fatalf("bad probe label %q, %v", name, err)
			}
			seen[name] = true
		}
	}
	for _, n := range []int{-1, 65} {
		if _, err := pressureName("h2", n); err == nil {
			t.Fatal("expected a bounded probe series")
		}
	}
}
