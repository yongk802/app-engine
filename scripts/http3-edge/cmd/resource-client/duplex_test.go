package main

import "testing"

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
