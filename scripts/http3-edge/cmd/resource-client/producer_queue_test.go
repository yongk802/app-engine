package main

import (
	"bytes"
	"io"
	"net/http"
	"testing"

	"github.com/quic-go/quic-go/http3"
)

func TestEagerReceiverChangeOnlyAppliesToTheTwoExtraPhases(t *testing.T) {
	for _, p := range []int{2, 3} {
		c, closeClient := newClient(p, true, nil)
		defer closeClient()
		if widenReceiver(c, "sustained") == nil || widenReceiver(c, "pressure-aggregate") == nil {
			t.Fatal("unrelated profile changed")
		}
		check := func(size int) {
			switch tr := c.Transport.(type) {
			case *http.Transport:
				if int(tr.HTTP2.MaxReceiveBufferPerStream) != size || int(tr.HTTP2.MaxReceiveBufferPerConnection) != 8*size {
					t.Fatal("unexpected H2 budget")
				}
			case *http3.Transport:
				q := tr.QUICConfig
				if q.MaxStreamReceiveWindow != uint64(size) || q.InitialStreamReceiveWindow != uint64(size) || q.MaxConnectionReceiveWindow != uint64(8*size) || q.InitialConnectionReceiveWindow != uint64(8*size) {
					t.Fatal("unexpected H3 budget")
				}
			default:
				t.Fatal("unknown transport")
			}
		}
		check(32 << 10)
		if err := widenReceiver(c, "pressure-pipe"); err != nil {
			t.Fatal(err)
		}
		check(1 << 20)
	}
}

func TestEagerResumeRequiresExactBytesAndCleanEOF(t *testing.T) {
	packet := make([]byte, 256)
	for i := range packet {
		packet[i] = byte(i)
	}
	valid := bytes.Repeat(packet, eagerSize/len(packet))
	if err := verifyEager(bytes.NewReader(valid)); err != nil {
		t.Fatal(err)
	}
	for _, data := range [][]byte{valid[1:], append(bytes.Clone(valid), 0), bytes.Repeat([]byte{3}, eagerSize)} {
		if verifyEager(bytes.NewReader(data)) == nil {
			t.Fatal("accepted invalid eager body")
		}
	}
	if verifyEager(io.MultiReader(bytes.NewReader(valid), badEnd{})) == nil {
		t.Fatal("accepted unclean EOF")
	}
}

type badEnd struct{}

func TestEagerWaitsForWindowFillBeforeMeasuringPlateau(t *testing.T) {
	state := eagerState{Active: eagerSlots}
	// All slots had waited for private credit, but six were still
	// filling the 1 MiB peer window on the first wide trial.
	for _, sent := range []int{1097728, 1097728, 999424, 966656, 671744, 540672, 294912, 147456} {
		state.Slots = append(state.Slots, eagerSlot{Sent: sent, Retained: eagerSize, Outstanding: 32768, Waits: 1})
	}
	if !state.stalled("inline") || state.atWindow("inline", true) {
		t.Fatal("premature wide sample")
	}
	if !state.atWindow("inline", false) {
		t.Fatal("missing narrow fill")
	}
	for i := range state.Slots {
		state.Slots[i].Sent = 1097728
	}
	if !state.atWindow("inline", true) {
		t.Fatal("missing wide fill")
	}
	state.Slots[2].Sent = (1 << 20) - 1
	if state.atWindow("inline", true) {
		t.Fatal("one short stream was overlooked")
	}
}

func (badEnd) Read([]byte) (int, error) { return 0, io.ErrUnexpectedEOF }

func TestEagerSamplesRequireARealStall(t *testing.T) {
	sample := eagerSlot{Forwarded: 32768, Pipe: 16384, Capacity: 16384, Limit: 64 << 20,
		RSS: 1 << 20, VMS: 2 << 20, Unprivileged: true, Sent: 32768, Outstanding: 32768, Waits: 1}
	if !sample.stalled("pipe") {
		t.Fatal("missing full pipe")
	}
	for _, mutate := range []func(*eagerSlot){
		func(s *eagerSlot) { s.Pipe-- }, func(s *eagerSlot) { s.Sent++ }, func(s *eagerSlot) { s.Capacity++ },
		func(s *eagerSlot) { s.Limit++ }, func(s *eagerSlot) { s.VMS = s.Limit + 1 }, func(s *eagerSlot) { s.Unprivileged = false },
		func(s *eagerSlot) { s.Retained = eagerSize }, func(s *eagerSlot) { s.Outstanding = 0 }, func(s *eagerSlot) { s.Waits = 0 },
	} {
		broken := sample
		mutate(&broken)
		if broken.stalled("pipe") {
			t.Fatalf("accepted bad sample %+v", broken)
		}
	}
	if sample.stalled("inline") {
		t.Fatal("accepted wrong control")
	}
	sample = eagerSlot{Retained: eagerSize, Sent: 32768, Outstanding: 32768, Waits: 1}
	if !sample.stalled("inline") {
		t.Fatal("missing in-process counterexample")
	}
}
