package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
	"sync/atomic"
	"time"
)

// Paused upload and download requests share a frontend connection. The
// third stream must complete before either pressured direction can resume.
const heldSize = 6 << 20

type creditSample struct {
	Sent        int    `json:"sent"`
	Outstanding int    `json:"outstanding"`
	Peak        int    `json:"peak"`
	Waits       int    `json:"waits"`
	State       string `json:"state"`
}

func stalled(first, last creditSample, before, after int64) bool {
	return before > 0 && before == after && after < heldSize &&
		first.State == "streaming" && last.State == "streaming" &&
		first.Sent == last.Sent && first.Sent > 0 && first.Waits > 0 && last.Waits >= first.Waits &&
		first.Peak > 0 && last.Peak >= first.Peak && last.Peak <= 32<<10 &&
		first.Outstanding > 0 && first.Outstanding == last.Outstanding && last.Outstanding <= last.Peak
}

// Re-read the initial 4 KiB prefix and compare every SSE byte, including
// separators and the last EOF. Retain only one frame of the slow stream.
func verifyResumedEvents(body io.Reader, count int) (int, error) {
	payload := bytes.Repeat([]byte{'x'}, 65536)
	buf := make([]byte, len(payload)+128)
	total := 0
	for index := range count {
		expected := fmt.Sprintf("data: {\"index\": %d, \"payload\": \"%s\"}\n\n", index, payload)
		frame := buf[:len(expected)]
		if _, err := io.ReadFull(body, frame); err != nil || string(frame) != expected {
			return 0, errors.New("unverified event after download resume")
		}
		total += len(frame)
	}
	if _, err := io.ReadFull(body, buf[:1]); err != io.EOF {
		return 0, errors.New("missing clean end after resumed events")
	}
	return total, nil
}

type countingUpload struct {
	payload *bytes.Reader
	read    atomic.Int64
}

func (r *countingUpload) Read(p []byte) (int, error) {
	n, err := r.payload.Read(p)
	r.read.Add(int64(n))
	return n, err
}

type duplexObservation struct {
	Protocol         int          `json:"protocol"`
	Action           string       `json:"action"`
	First            creditSample `json:"producer_first"`
	Last             creditSample `json:"producer_last"`
	UploadFirst      int64        `json:"upload_first_bytes"`
	UploadLast       int64        `json:"upload_last_bytes"`
	PausedMS         int64        `json:"paused_ms"`
	PeerMS           float64      `json:"peer_ms"`
	PeerOK           bool         `json:"peer_ok"`
	DownloadCancelMS float64      `json:"download_cancel_ms,omitempty"`
	UploadCancelMS   float64      `json:"upload_cancel_ms,omitempty"`
	Verified         int          `json:"verified_upload_bytes,omitempty"`
	Download         int          `json:"verified_sse_wire_bytes,omitempty"`
	Recovery         bool         `json:"recovery_ok"`
	Outcome          string       `json:"outcome"`
}

func (r *run) jsonControl(ctx context.Context, l lane, method, path string, target any) error {
	response, err := r.pressureRequest(ctx, l, method, path, nil)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	return json.NewDecoder(io.LimitReader(response.Body, 4096)).Decode(target)
}

func (r *run) confirmShort(ctx context.Context, l lane, method, path string) bool {
	var reply struct{ OK bool }
	return r.jsonControl(ctx, l, method, path, &reply) == nil && reply.OK
}

func (r *run) waitState(ctx context.Context, l lane, path, state string) error {
	deadline, stop := context.WithTimeout(ctx, 2*time.Second)
	defer stop()
	for {
		var receipt struct{ State string }
		if err := r.jsonControl(deadline, l, http.MethodGet, path, &receipt); err != nil {
			return err
		}
		if receipt.State == state {
			return nil
		}
		select {
		case <-deadline.Done():
			return fmt.Errorf("did not observe %s on protocol %d", state, l.Protocol)
		case <-time.After(10 * time.Millisecond):
		}
	}
}

func (r *run) heldUpload(ctx context.Context, l lane, token string, body *countingUpload, digest string) error {
	resp, err := r.pressureRequest(ctx, l, http.MethodPost, "held-upload/"+token, body)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	var receipt struct {
		Bytes  int
		SHA256 string
	}
	if json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&receipt) != nil ||
		receipt.Bytes != heldSize || receipt.SHA256 != digest {
		return errors.New("corrupt resumed upload")
	}
	return nil
}

func (r *run) duplexLane(l lane, action string) (result error) {
	ctx, stop := context.WithTimeout(context.Background(), 13*time.Second)
	defer stop()
	token := "duplex-" + action + "-" + l.Name
	sample := duplexObservation{Protocol: l.Protocol, Action: action, Outcome: "failed"}
	defer func() {
		r.lock.Lock()
		defer r.lock.Unlock()
		if err := r.out.Encode(sample); err != nil && result == nil {
			result = err
		}
	}()
	download, cancelDownload := context.WithCancel(ctx)
	defer cancelDownload()
	resp, err := r.pressureRequest(download, l, http.MethodGet, "events?count=200&interval_ms=0&event_bytes=65536&probe="+token, nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	first := make([]byte, 4096)
	if _, err := io.ReadFull(resp.Body, first); err != nil || !bytes.HasPrefix(first, []byte("data: ")) {
		return errors.New("missing concurrent download")
	}
	payload := bytes.Repeat([]byte{0x3a}, heldSize)
	digest := fmt.Sprintf("%x", sha256.Sum256(payload))
	producer := &countingUpload{payload: bytes.NewReader(payload)}
	uploadCtx, cancelUpload := context.WithCancel(ctx)
	done := make(chan error, 1)
	go func() { done <- r.heldUpload(uploadCtx, l, token, producer, digest) }()
	defer func() {
		cancelUpload()
		if done != nil {
			select {
			case <-done:
			case <-ctx.Done():
			}
		}
	}()
	held := "held-upload/" + token
	if err := r.waitState(ctx, l, held, "waiting"); err != nil {
		return err
	}
	time.Sleep(350 * time.Millisecond)
	if err := r.jsonControl(ctx, l, http.MethodGet, "window/"+token, &sample.First); err != nil {
		return err
	}
	sample.UploadFirst = producer.read.Load()
	pause := time.Now()
	sample.PeerOK = r.confirmShort(ctx, l, http.MethodGet, "short")
	sample.PeerMS = float64(time.Since(pause).Microseconds()) / 1000
	time.Sleep(750 * time.Millisecond)
	if err := r.jsonControl(ctx, l, http.MethodGet, "window/"+token, &sample.Last); err != nil {
		return err
	}
	sample.UploadLast = producer.read.Load()
	sample.PausedMS = time.Since(pause).Milliseconds()
	var heldState struct{ State string }
	if r.jsonControl(ctx, l, http.MethodGet, held, &heldState) != nil || heldState.State != "waiting" ||
		!sample.PeerOK || !stalled(sample.First, sample.Last, sample.UploadFirst, sample.UploadLast) {
		return errors.New("missing simultaneous pressure or independent progress")
	}
	start := time.Now()
	if action == "cancel" {
		cancelUpload()
	} else if !r.confirmShort(ctx, l, http.MethodPost, "resume-upload/"+token) {
		return errors.New("could not resume stalled upload")
	}
	select {
	case err = <-done:
		done = nil
	case <-ctx.Done():
		return ctx.Err()
	}
	if action == "cancel" {
		if err == nil {
			return errors.New("cancelled upload finished")
		}
		if err := r.waitState(ctx, l, held, "cancelled"); err != nil {
			return err
		}
		sample.UploadCancelMS = float64(time.Since(start).Microseconds()) / 1000
	} else {
		if err != nil {
			return err
		}
		sample.Verified = heldSize
	}
	if action == "cancel" {
		start = time.Now()
		cancelDownload()
		resp.Body.Close()
		if err := r.waitState(ctx, l, "probe/"+token, "cancelled"); err != nil {
			return err
		}
		sample.DownloadCancelMS = float64(time.Since(start).Microseconds()) / 1000
	} else {
		sample.Download, err = verifyResumedEvents(io.MultiReader(bytes.NewReader(first), resp.Body), 200)
		if err != nil {
			return err
		}
		producer, err := r.readProducerProbe(ctx, l, token)
		if err != nil || producer.State != "completed" || producer.EventCount != 200 {
			return errors.New("missing upstream completion after resume")
		}
	}
	sample.Recovery = r.confirmShort(ctx, l, http.MethodGet, "short")
	if !sample.Recovery {
		return errors.New("request after pressure failed")
	}
	sample.Outcome = "ok"
	return nil
}

func (r *run) duplexPressure(lanes []lane) error {
	for _, action := range []string{"resume", "cancel"} {
		var group sync.WaitGroup
		results := make([]error, len(lanes))
		for i, l := range lanes {
			group.Go(func() { results[i] = r.duplexLane(l, action) })
		}
		group.Wait()
		if err := errors.Join(results...); err != nil {
			return err
		}
	}
	return nil
}
