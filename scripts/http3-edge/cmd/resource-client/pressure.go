package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
	"time"
)

var (
	errProducerBusy = errors.New("fixture producer capacity reached")
	errEdgeBusy     = errors.New("edge exchange capacity reached")
	errIdentityBusy = errors.New("identity exchange capacity reached")
)

type producerProbe struct {
	ObservedNS int64  `json:"observed_ns,omitempty"`
	State      string `json:"state"`
	EventCount int    `json:"event_count"`
}

func (r *run) pressureRequest(ctx context.Context, l lane, method, suffix string, body io.Reader) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, method, r.origin+l.Path+suffix, body)
	if err != nil {
		return nil, errors.New("could not build pressure request")
	}
	req.AddCookie(&http.Cookie{Name: "app_engine_session", Value: l.Cookie})
	req.Header.Set("Accept-Encoding", "identity")
	if body != nil {
		req.Header.Set("Content-Type", "application/octet-stream")
	}
	response, err := l.client.Do(req)
	if err != nil {
		return nil, errors.New("pressure request transport failure")
	}
	if response.ProtoMajor != l.Protocol || response.TLS == nil ||
		response.TLS.Version != tls.VersionTLS13 || response.TLS.CurveID != tls.X25519MLKEM768 ||
		len(response.TLS.VerifiedChains) == 0 {
		response.Body.Close()
		return nil, fmt.Errorf("pressure request returned status %d over protocol %d",
			response.StatusCode, response.ProtoMajor)
	}
	if response.StatusCode != http.StatusOK {
		defer response.Body.Close()
		switch response.StatusCode {
		case http.StatusServiceUnavailable:
			if body, e := io.ReadAll(io.LimitReader(response.Body, 64)); e == nil {
				switch string(body) {
				case "edge busy\n":
					return nil, errEdgeBusy
				case "producer busy\n":
					return nil, errProducerBusy
				}
			}
		case http.StatusTooManyRequests:
			var reply struct{ Detail struct{ Code string } }
			if json.NewDecoder(io.LimitReader(response.Body, 4096)).Decode(&reply) == nil && reply.Detail.Code == "identity_concurrency_limit" {
				return nil, errIdentityBusy
			}
		}
		return nil, fmt.Errorf("unexpected pressure response status %d", response.StatusCode)
	}
	return response, nil
}

func (r *run) readProducerProbe(ctx context.Context, l lane, name string) (producerProbe, error) {
	var probe producerProbe
	response, err := r.pressureRequest(ctx, l, http.MethodGet, "probe/"+name, nil)
	if err != nil {
		return probe, err
	}
	defer response.Body.Close()
	if json.NewDecoder(io.LimitReader(response.Body, 1024)).Decode(&probe) != nil {
		return probe, errors.New("could not read producer probe")
	}
	return probe, nil
}

func pressureName(lane string, repetition int) (string, error) {
	if repetition < 0 || repetition > 64 {
		return "", errors.New("invalid pressure repetition")
	}
	name := "resource-pressure-" + lane
	if repetition > 0 {
		name += fmt.Sprintf("-%d", repetition)
	}
	return name, nil
}

func (r *run) pressure(l lane, repetition int) error {
	name, err := pressureName(l.Name, repetition)
	if err != nil {
		return err
	}
	return r.pressureStream(l, name, 300*time.Millisecond, true)
}

func (r *run) aggregatePressure(lanes []lane) error {
	var group sync.WaitGroup
	const perLane = 4
	outcomes := make(chan error, perLane*len(lanes))
	for _, l := range lanes {
		for i := range perLane {
			label := fmt.Sprintf("aggregate-%s-%d", l.Name, i)
			group.Go(func() { outcomes <- r.pressureStream(l, label, 1200*time.Millisecond, false) })
		}
	}
	group.Wait()
	close(outcomes)
	var errs []error
	for err := range outcomes {
		errs = append(errs, err)
	}
	return errors.Join(errs...)
}

func (r *run) pressureStream(l lane, name string, pause time.Duration, uploadCheck bool) (result error) {
	ctx, stop := context.WithTimeout(context.Background(), 15*time.Second)
	defer stop()
	streamCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	response, err := r.pressureRequest(streamCtx, l, http.MethodGet,
		"events?count=200&interval_ms=0&event_bytes=65536&probe="+name, nil)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	sample := make([]byte, 4096)
	if _, err := io.ReadFull(response.Body, sample); err != nil ||
		!bytes.HasPrefix(sample, []byte("data: ")) {
		return errors.New("fast producer did not return a valid first event")
	}

	// The client consumes no more download bytes. Poll on a sibling
	// stream to verify front-to-back flow control with an active peer.
	time.Sleep(350 * time.Millisecond)
	first, err := r.readProducerProbe(ctx, l, name)
	if err != nil {
		return err
	}
	time.Sleep(pause)
	last, err := r.readProducerProbe(ctx, l, name)
	if err != nil {
		return err
	}
	stats := pressureObservation{
		Protocol: l.Protocol, OfferedEvents: 200, EventBytes: 65536,
		ReadBytes: len(sample), ProducerFirst: first, ProducerLast: last,
		ObservedPauseMS: int(pause.Milliseconds()),
		Probe:           name,
	}
	defer func() {
		r.lock.Lock()
		defer r.lock.Unlock()
		if err := r.out.Encode(stats); err != nil && result == nil {
			result = errors.New("could not save pressure observation")
		}
	}()
	if first.State != "streaming" || last.State != "streaming" ||
		last.EventCount >= stats.OfferedEvents || last.EventCount-first.EventCount > 1 {
		return errors.New("slow consumer did not bound producer progress")
	}
	cancellation := time.Now()
	stats.CancelNS = pressureClock()
	cancel()
	_ = response.Body.Close()
	pollCtx, stopPolling := context.WithTimeout(ctx, 2*time.Second)
	defer stopPolling()
	if err := observeCancellation(pollCtx, &stats, func() (producerProbe, error) {
		return r.readProducerProbe(pollCtx, l, name)
	}); err != nil {
		stats.FinishedNS = pressureClock()
		return err
	}
	stats.FinishedNS = pressureClock()
	stats.CancelObservedMS = float64(time.Since(cancellation).Microseconds()) / 1000

	if !uploadCheck {
		stats.Outcome = "ok"
		return nil
	}

	upload := bytes.Repeat([]byte{0xa5}, 6<<20)
	payloadHash := fmt.Sprintf("%x", sha256.Sum256(upload))
	uploadResponse, err := r.pressureRequest(ctx, l, http.MethodPost, "upload", bytes.NewReader(upload))
	if err != nil {
		return err
	}
	defer uploadResponse.Body.Close()
	var receipt struct {
		Bytes  int
		SHA256 string
	}
	if json.NewDecoder(io.LimitReader(uploadResponse.Body, 4096)).Decode(&receipt) != nil ||
		receipt.Bytes != len(upload) || receipt.SHA256 != payloadHash {
		return errors.New("large upload receipt failed integrity check")
	}
	stats.VerifiedUploadBytes = receipt.Bytes
	stats.Outcome = "ok"
	return nil
}

// The dispatch overlay supplies the same guest monotonic clock as the
// producer. Plain clients do not emit a synthetic monotonic timestamp.
var pressureClock = func() int64 { return 0 }

func observeCancellation(ctx context.Context, stats *pressureObservation, read func() (producerProbe, error)) error {
	ticker := time.NewTicker(10 * time.Millisecond)
	defer ticker.Stop()
	for {
		stats.Polls++
		probe, err := read()
		if err != nil {
			stats.Stage = "poll_error"
			if ctx.Err() != nil {
				stats.Stage = "poll_deadline"
			}
			return err
		}
		if probe.State == "cancelled" {
			stats.AfterCancel = probe
			stats.Stage = "confirmed"
			return nil
		}
		if ctx.Err() != nil {
			break
		}
		select {
		case <-ticker.C:
			continue
		case <-ctx.Done():
		}
		break
	}
	stats.Stage = "producer_pending"
	return errors.New("upstream did not observe cancellation within the pressure deadline")
}

type pressureObservation struct {
	Stage               string        `json:"cancel_stage,omitempty"`
	CancelNS            int64         `json:"client_cancel_ns,omitempty"`
	FinishedNS          int64         `json:"poll_finished_ns,omitempty"`
	Polls               int           `json:"polls,omitempty"`
	Probe               string        `json:"probe"`
	Protocol            int           `json:"protocol"`
	OfferedEvents       int           `json:"offered_events"`
	EventBytes          int           `json:"event_bytes"`
	ReadBytes           int           `json:"client_download_bytes_read"`
	ProducerFirst       producerProbe `json:"producer_first"`
	ProducerLast        producerProbe `json:"producer_last"`
	ObservedPauseMS     int           `json:"producer_check_interval_ms"`
	CancelObservedMS    float64       `json:"cancel_observed_ms,omitempty"`
	AfterCancel         producerProbe `json:"producer_after_cancel"`
	VerifiedUploadBytes int           `json:"verified_upload_bytes,omitempty"`
	Outcome             string        `json:"outcome,omitempty"`
}
