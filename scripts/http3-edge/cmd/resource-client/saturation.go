package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
	"time"
)

func distinctIdentities(lanes []lane) bool {
	if len(lanes) != 4 {
		return false
	}
	cookies, paths := map[string]bool{}, map[string]bool{}
	for _, l := range lanes {
		if l.Cookie == "" || !sessionPath.MatchString(l.Path) || cookies[l.Cookie] || paths[l.Path] {
			return false
		}
		cookies[l.Cookie], paths[l.Path] = true, true
	}
	return true
}

type saturationObservation struct {
	EdgeBusy     int    `json:"drain_edge_busy"`
	ProducerBusy int    `json:"drain_producer_busy"`
	IdentityBusy int    `json:"drain_identity_busy"`
	HeldH2       int    `json:"held_h2"`
	HeldH3       int    `json:"held_h3"`
	Refused      int    `json:"refused_status"`
	Cancelled    int    `json:"upstream_cancelled"`
	Recovered    int    `json:"identities_recovered"`
	Peak         int    `json:"producer_peak_bytes"`
	Waits        int    `json:"producer_waits"`
	DrainMS      int64  `json:"batch_observed_ms"`
	Outcome      string `json:"outcome"`
}

func (r *run) requireBusy(ctx context.Context, l lane) error {
	resp, err := r.pressureRequest(ctx, l, http.MethodGet, "short", nil)
	if resp != nil {
		resp.Body.Close()
	}
	if !errors.Is(err, errEdgeBusy) {
		return fmt.Errorf("expected aggregate edge refusal, got %v", err)
	}
	return nil
}

type drainProbe struct {
	EdgeBusy, IdentityBusy, ProducerBusy int
	Sample                               creditSample
}

// Cancellation can still be in flight when an independent, read-only
// status query arrives. Keep each validated refusal visible and never
// retry malformed receipts, transport failures, or HTTP 502 responses.
func observeDrain(ctx context.Context, request func(*creditSample) error) (drainProbe, error) {
	var probe drainProbe
	for {
		var current creditSample
		err := request(&current)
		switch {
		case errors.Is(err, errEdgeBusy):
			probe.EdgeBusy++
		case errors.Is(err, errProducerBusy):
			probe.ProducerBusy++
		case errors.Is(err, errIdentityBusy):
			probe.IdentityBusy++
		case err != nil:
			return probe, err
		case current.State == "cancelled":
			probe.Sample = current
			return probe, nil
		case current.State != "streaming":
			return probe, errors.New("unexpected producer state during drain")
		}
		select {
		case <-ctx.Done():
			return probe, ctx.Err()
		case <-time.After(10 * time.Millisecond):
		}
	}
}

func (r *run) saturate(identities []lane, loss *labDatagrams) (result error) {
	if !distinctIdentities(identities) {
		return errors.New("need four separate authorized identities")
	}
	ctx, stop := context.WithTimeout(context.Background(), 22*time.Second)
	defer stop()
	stats := saturationObservation{Outcome: "failed"}
	defer func() {
		if err := r.out.Encode(stats); err != nil && result == nil {
			result = err
		}
	}()
	// Four connections per identity. Keep spare stream slots on each
	// connection so the 65th request can reach the global exchange gate.
	var peers [16]lane
	for i := range peers {
		peers[i] = identities[i/4]
		peers[i].Protocol = 2 + i%2
		var closeClient func()
		peers[i].client, closeClient = newClient(peers[i].Protocol, true, loss)
		defer closeClient()
	}
	streams, cancel := context.WithCancel(ctx)
	var responses [64]*http.Response
	release := sync.OnceFunc(func() {
		cancel()
		for _, resp := range responses {
			if resp != nil {
				resp.Body.Close()
			}
		}
	})
	defer release()
	var group sync.WaitGroup
	var outcomes [64]error
	for i := range responses {
		group.Go(func() {
			resp, err := r.pressureRequest(streams, peers[i/4], "GET", fmt.Sprintf("events?count=200&interval_ms=0&event_bytes=65536&probe=full-%d", i), nil)
			if err != nil {
				outcomes[i] = err
				return
			}
			responses[i] = resp
			buf := make([]byte, 4096)
			if _, err := io.ReadFull(resp.Body, buf); err != nil || !bytes.HasPrefix(buf, []byte("data: ")) {
				outcomes[i] = errors.New("incomplete held response")
			}
		})
	}
	group.Wait()
	for i, err := range outcomes {
		if err != nil {
			return err
		}
		if responses[i].ProtoMajor == 3 {
			stats.HeldH3++
		} else {
			stats.HeldH2++
		}
	}
	time.Sleep(1200 * time.Millisecond)
	if err := r.requireBusy(ctx, peers[0]); err != nil {
		return err
	}
	if err := r.requireBusy(ctx, peers[1]); err != nil {
		return err
	}
	stats.Refused = 503
	start := time.Now()
	release()
	// Verify all original probe IDs, with only one poller per identity.
	var probes [64]drainProbe
	for subject := range identities {
		group.Go(func() {
			for j := range 16 {
				i := 16*subject + j
				l := peers[i/4]
				path := fmt.Sprintf("window/full-%d", i)
				deadline, stop := context.WithTimeout(ctx, 2*time.Second)
				probes[i], outcomes[i] = observeDrain(deadline, func(s *creditSample) error {
					return r.jsonControl(deadline, l, http.MethodGet, path, s)
				})
				stop()
			}
		})
	}
	group.Wait()
	stats.DrainMS = time.Since(start).Milliseconds()
	for i, probe := range probes {
		s := probe.Sample
		stats.EdgeBusy += probe.EdgeBusy
		stats.ProducerBusy += probe.ProducerBusy
		stats.IdentityBusy += probe.IdentityBusy
		if outcomes[i] != nil {
			return outcomes[i]
		}
		if s.State != "cancelled" || s.Waits == 0 || s.Peak <= 0 || s.Peak > 32<<10 {
			return errors.New("missing bounded cancellation")
		}
		stats.Cancelled++
		stats.Peak = max(stats.Peak, s.Peak)
		stats.Waits += s.Waits
	}
	for i := range identities {
		if !r.confirmShort(ctx, peers[4*i], http.MethodGet, "short") {
			return errors.New("identity failed to recover")
		}
		stats.Recovered++
	}
	stats.Outcome = "ok"
	return nil
}
