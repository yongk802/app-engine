package main

import (
	"bytes"
	"context"
	"crypto/tls"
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
	HeldH2    int    `json:"held_h2"`
	HeldH3    int    `json:"held_h3"`
	Refused   int    `json:"refused_status"`
	Cancelled int    `json:"upstream_cancelled"`
	Recovered int    `json:"identities_recovered"`
	Peak      int    `json:"producer_peak_bytes"`
	Waits     int    `json:"producer_waits"`
	DrainMS   int64  `json:"batch_observed_ms"`
	Outcome   string `json:"outcome"`
}

func (r *run) requireBusy(ctx context.Context, l lane) error {
	req, err := http.NewRequestWithContext(ctx, "GET", r.origin+l.Path+"short", nil)
	if err != nil {
		return errors.New("invalid capacity request")
	}
	req.AddCookie(&http.Cookie{Name: "app_engine_session", Value: l.Cookie})
	resp, err := l.client.Do(req)
	if err != nil {
		return errors.New("no overload response")
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 64))
	if err != nil || resp.StatusCode != 503 || string(body) != "edge busy\n" ||
		resp.ProtoMajor != l.Protocol || resp.TLS == nil || len(resp.TLS.VerifiedChains) == 0 ||
		resp.TLS.Version != tls.VersionTLS13 || resp.TLS.CurveID != tls.X25519MLKEM768 {
		return fmt.Errorf("expected aggregate edge refusal, status %d", resp.StatusCode)
	}
	return nil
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
	var samples [64]creditSample
	for subject := range identities {
		group.Go(func() {
			for j := range 16 {
				i := 16*subject + j
				l := peers[i/4]
				path := fmt.Sprintf("window/full-%d", i)
				outcomes[i] = r.waitState(ctx, l, path, "cancelled")
				if outcomes[i] == nil {
					outcomes[i] = r.jsonControl(ctx, l, http.MethodGet, path, &samples[i])
				}
			}
		})
	}
	group.Wait()
	stats.DrainMS = time.Since(start).Milliseconds()
	for i, s := range samples {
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
