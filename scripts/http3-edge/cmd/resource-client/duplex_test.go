package main

import (
	"bytes"
	"io"
	"testing"
)

func TestDuplexProofRequiresStalledProducerAndIndependentProgress(t *testing.T) {
	good := creditSample{Sent: 81920, Peak: 32768, Outstanding: 32768, Waits: 3, State: "streaming"}
	if !stalled(good, good, 65536, 65536) {
		t.Fatal("stable, bounded pressure not detected")
	}
	for _, bad := range []creditSample{
		{Sent: 81921, Peak: 32768, Outstanding: 32768, Waits: 3, State: "streaming"},
		{Sent: 81920, Peak: 32769, Outstanding: 32768, Waits: 3, State: "streaming"},
		{Sent: 81920, Peak: 32768, Outstanding: 32768, Waits: 0, State: "streaming"},
		{Sent: 81920, Peak: 32768, Outstanding: 32768, Waits: 3, State: "completed"},
	} {
		if stalled(good, bad, 65536, 65536) {
			t.Fatal("accepted invalid producer sample")
		}
	}
	if stalled(good, good, 65536, 67584) || stalled(good, good, 6<<20, 6<<20) || stalled(good, good, 0, 0) {
		t.Fatal("a finished, advancing or never-started upload is not stalled")
	}
}

func TestResumeRequiresEveryEventAndCompleteFraming(t *testing.T) {
	payload := bytes.Repeat([]byte("x"), 65536)
	frame := func(index byte) []byte {
		return bytes.Join([][]byte{[]byte(`data: {"index": `), {index}, []byte(`, "payload": "`), payload, []byte("\"}\n\n")}, nil)
	}
	valid := append(frame('0'), frame('1')...)
	for _, split := range []int{1, 4096, 65536, len(valid)} {
		n, err := verifyResumedEvents(io.MultiReader(bytes.NewReader(valid[:split]), bytes.NewReader(valid[split:])), 2)
		if err != nil || n != len(valid) {
			t.Fatalf("resume broke at %d: %v, %d", split, err, n)
		}
	}
	corrupt := bytes.Clone(valid)
	corrupt[len(corrupt)-20] = 'y'
	for _, invalid := range [][]byte{nil, valid[:len(valid)-1], append(bytes.Clone(valid), 1), append(frame('0'), frame('0')...), corrupt} {
		if _, err := verifyResumedEvents(bytes.NewReader(invalid), 2); err == nil {
			t.Fatal("invalid stream appeared complete")
		}
	}
}
