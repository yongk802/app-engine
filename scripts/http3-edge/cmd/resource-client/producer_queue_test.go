package main

import (
	"bytes"
	"io"
	"testing"
)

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
