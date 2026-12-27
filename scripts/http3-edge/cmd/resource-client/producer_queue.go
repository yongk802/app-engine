package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
	"time"

	"github.com/quic-go/quic-go/http3"
)

// Keep both signed lanes on the exact same transports and loss shim.
// Only the eager diagnostic may enlarge a client's receive allowance.
func widenReceiver(client *http.Client, mode string) error {
	if mode != "pressure-inline" && mode != "pressure-pipe" {
		return errors.New("unexpected receiver profile")
	}
	switch tr := client.Transport.(type) {
	case *http.Transport:
		if tr.HTTP2 != nil {
			tr.HTTP2.MaxReceiveBufferPerStream = 1 << 20
			tr.HTTP2.MaxReceiveBufferPerConnection = 8 << 20
			return nil
		}
	case *http3.Transport:
		if q := tr.QUICConfig; q != nil {
			q.InitialStreamReceiveWindow, q.MaxStreamReceiveWindow = 1<<20, 1<<20
			q.InitialConnectionReceiveWindow, q.MaxConnectionReceiveWindow = 8<<20, 8<<20
			return nil
		}
	}
	return errors.New("missing receiver configuration")
}

const (
	eagerSize   = 3 << 20
	eagerDigest = "f6dd7fec8584ad00219a447071c1fa368a1caee4d9c146083d233713ddccd2c0"
	eagerSlots  = 8
	eagerPath   = "lab-queue/"
)

// Validate the complete deterministic body, including EOF, without
// accumulating a second copy of the large response in the load client.
func verifyEager(reader io.Reader) error {
	hash := sha256.New()
	n, err := io.Copy(hash, io.LimitReader(reader, eagerSize+1))
	if err != nil || n != eagerSize || fmt.Sprintf("%x", hash.Sum(nil)) != eagerDigest {
		return errors.New("invalid eager response")
	}
	return nil
}

type eagerSlot struct {
	Sent         int  `json:"sent"`
	Forwarded    int  `json:"forwarded"`
	Retained     int  `json:"retained"`
	Outstanding  int  `json:"outstanding"`
	Waits        int  `json:"waits"`
	Pipe         int  `json:"pipe"`
	Capacity     int  `json:"capacity"`
	Limit        int  `json:"limit"`
	RSS          int  `json:"rss"`
	VMS          int  `json:"vms"`
	Unprivileged bool `json:"unprivileged"`
}

func (s eagerSlot) stalled(mode string) bool {
	if s.Sent <= 0 || s.Sent >= eagerSize || s.Outstanding <= 0 || s.Outstanding > 32<<10 || s.Waits <= 0 {
		return false
	}
	if mode == "inline" {
		return s.Retained == eagerSize && s.Forwarded == 0 && s.Pipe == 0 && s.Capacity == 0
	}
	return mode == "pipe" && s.Pipe == 16<<10 && s.Capacity == s.Pipe && s.Retained == 0 &&
		s.Forwarded == s.Sent && s.Unprivileged && s.Limit == 64<<20 && s.RSS > 0 && s.RSS <= s.VMS && s.VMS <= s.Limit
}

type eagerState struct {
	Active    int         `json:"active"`
	Slots     []eagerSlot `json:"slots"`
	Retained  int         `json:"retained_bytes"`
	Pipe      int         `json:"pipe_bytes"`
	Opened    int         `json:"opened"`
	Reaped    int         `json:"reaped"`
	Refused   int         `json:"refused"`
	Completed int         `json:"completed"`
	Cancelled int         `json:"cancelled"`
	Failed    int         `json:"failed"`
}

func (s eagerState) stalled(mode string) bool {
	if s.Active != eagerSlots || len(s.Slots) != s.Active {
		return false
	}
	for _, v := range s.Slots {
		if !v.stalled(mode) {
			return false
		}
	}
	return true
}

func (s eagerState) atWindow(mode string, wide bool) bool {
	target := 32 << 10
	if wide {
		target = 1 << 20
	}
	if !s.stalled(mode) {
		return false
	}
	for _, slot := range s.Slots {
		if slot.Sent < target {
			return false
		}
	}
	return true
}

func unchanged(mode string, before, after eagerState) bool {
	if !before.stalled(mode) || !after.stalled(mode) {
		return false
	}
	for i, a := range before.Slots {
		b := after.Slots[i]
		if a.Sent != b.Sent || a.Outstanding != b.Outstanding || a.Waits != b.Waits {
			return false
		}
	}
	return true
}

type eagerObservation struct {
	Filled    eagerState         `json:"filled"`
	SettleMS  int64              `json:"settle_ms"`
	Wide      bool               `json:"wide_receiver"`
	Mode      string             `json:"mode"`
	Stage     string             `json:"stage"`
	Before    eagerState         `json:"before"`
	First     eagerState         `json:"first"`
	Last      eagerState         `json:"last"`
	Cancelled eagerState         `json:"after_cancel"`
	Final     eagerState         `json:"final"`
	PausedMS  int64              `json:"paused_ms"`
	PeerMS    map[string]float64 `json:"peer_ms"`
	Refusals  map[string]int     `json:"extra_status"`
	CancelMS  float64            `json:"cancel_batch_ms"`
	Held      map[string]int     `json:"held"`
	Verified  map[string]int     `json:"resumed_digests"`
	Recovered map[string]bool    `json:"recovered"`
}

func (r *run) pollEager(ctx context.Context, l lane, state *eagerState, condition func(eagerState) bool) error {
	for {
		var current eagerState
		if err := r.jsonControl(ctx, l, http.MethodGet, eagerPath+"state", &current); err != nil {
			return err
		}
		*state = current
		if current.Failed != 0 {
			return errors.New("worker error during pressure")
		}
		if condition(current) {
			return nil
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(20 * time.Millisecond):
		}
	}
}

type eagerReader struct {
	lane   lane
	body   io.ReadCloser
	prefix []byte
}

func (r *run) holdEager(ctx context.Context, l lane, mode string) (eagerReader, error) {
	resp, err := r.pressureRequest(ctx, l, http.MethodGet, eagerPath+mode, nil)
	if err != nil {
		return eagerReader{}, err
	}
	prefix := make([]byte, 4096)
	if _, err = io.ReadFull(resp.Body, prefix); err != nil || resp.TLS.NegotiatedProtocol != l.Name {
		resp.Body.Close()
		return eagerReader{}, errors.New("missing eager prefix or negotiated protocol")
	}
	for n, v := range prefix {
		if v != byte(n) {
			resp.Body.Close()
			return eagerReader{}, errors.New("invalid eager prefix")
		}
	}
	return eagerReader{lane: l, body: resp.Body, prefix: prefix}, nil
}

func (r *run) tryEagerPeers(ctx context.Context, lanes []lane, obs *eagerObservation) error {
	for _, l := range lanes {
		start := time.Now()
		if !r.confirmShort(ctx, l, http.MethodGet, "short") {
			return errors.New("peer blocked")
		}
		obs.PeerMS[l.Name] = float64(time.Since(start).Microseconds()) / 1000
		extra, err := r.pressureRequest(ctx, l, http.MethodGet, eagerPath+obs.Mode, nil)
		if extra != nil {
			extra.Body.Close()
		}
		if !errors.Is(err, errProducerBusy) {
			return errors.New("missing eager producer refusal")
		}
		obs.Refusals[l.Name] = 503
	}
	return nil
}

func resumeEager(streams []eagerReader, receipt map[string]int) error {
	var group sync.WaitGroup
	issues := make([]error, len(streams))
	for i, s := range streams {
		group.Go(func() {
			defer s.body.Close()
			issues[i] = verifyEager(io.MultiReader(bytes.NewReader(s.prefix), s.body))
		})
	}
	group.Wait()
	for i, err := range issues {
		if err != nil {
			return err
		}
		receipt[streams[i].lane.Name]++
	}
	return nil
}

func (r *run) eager(lanes []lane, mode string, wide bool) (err error) {
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	obs := eagerObservation{Mode: mode, Wide: wide, Stage: "preflight", PeerMS: map[string]float64{}, Refusals: map[string]int{},
		Held: map[string]int{}, Verified: map[string]int{}, Recovered: map[string]bool{}}
	defer func() { err = errors.Join(err, r.out.Encode(obs)) }()
	check := func(target *eagerState, test func(eagerState) bool) error {
		return r.pollEager(ctx, lanes[0], target, test)
	}
	if err = check(&obs.Before, func(s eagerState) bool { return s.Active == 0 }); err != nil {
		return err
	}
	obs.Stage = "hold"
	var held []eagerReader
	for i := 0; i < eagerSlots; i++ {
		s, e := r.holdEager(ctx, lanes[i%2], mode)
		if e != nil {
			return e
		}
		defer s.body.Close()
		held = append(held, s)
		obs.Held[s.lane.Name]++
	}
	obs.Stage = "fill"
	if err = check(&obs.Filled, func(s eagerState) bool { return s.atWindow(mode, wide) }); err != nil {
		return err
	}
	// The private producer can still advance as the last frames reach
	// the client's window. Use the same fixed settling time as the
	// original pressure probes, then take exactly one measured pair.
	settle := time.Now()
	time.Sleep(350 * time.Millisecond)
	obs.SettleMS = time.Since(settle).Milliseconds()
	obs.Stage = "stall"
	if err = check(&obs.First, func(s eagerState) bool { return true }); err != nil {
		return err
	}
	if !obs.First.atWindow(mode, wide) {
		return errors.New("missing full receiver window at start of stall")
	}
	start := time.Now()
	if err = r.tryEagerPeers(ctx, lanes, &obs); err != nil {
		return err
	}
	time.Sleep(800 * time.Millisecond)
	if err = check(&obs.Last, func(s eagerState) bool { return true }); err != nil {
		return err
	}
	obs.PausedMS = time.Since(start).Milliseconds()
	if !unchanged(mode, obs.First, obs.Last) {
		return errors.New("eager producer advanced during stall")
	}
	obs.Stage = "cancel"
	start = time.Now()
	for _, s := range held[:4] {
		s.body.Close()
	}
	if err = check(&obs.Cancelled, func(s eagerState) bool { return s.Active == 4 && s.Cancelled == obs.Before.Cancelled+4 }); err != nil {
		return err
	}
	obs.CancelMS = float64(time.Since(start).Microseconds()) / 1000
	obs.Stage = "resume"
	if err = resumeEager(held[4:], obs.Verified); err != nil {
		return err
	}
	obs.Stage = "recover"
	for _, l := range lanes {
		resp, e := r.pressureRequest(ctx, l, http.MethodGet, eagerPath+mode, nil)
		if e != nil {
			return e
		}
		err = verifyEager(resp.Body)
		resp.Body.Close()
		if err != nil {
			return err
		}
		obs.Recovered[l.Name] = true
	}
	if err = check(&obs.Final, func(s eagerState) bool { return s.Active == 0 && s.Opened == s.Reaped }); err != nil {
		return err
	}
	if obs.Final.Completed != obs.Before.Completed+6 || obs.Final.Refused != obs.Before.Refused+2 {
		return errors.New("unexpected eager completion or refusal count")
	}
	obs.Stage = "ok"
	return nil
}
