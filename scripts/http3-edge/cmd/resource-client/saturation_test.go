package main

import (
	"errors"
	"testing"
)

func TestSaturationRejectsMissingDuplicateAndOverlappingIdentities(t *testing.T) {
	lanes := []lane{{Cookie: "a", Path: "/api/app-engine/sessions/a/proxy/"}, {Cookie: "b", Path: "/api/app-engine/sessions/b/proxy/"}, {Cookie: "c", Path: "/api/app-engine/sessions/c/proxy/"}, {Cookie: "d", Path: "/api/app-engine/sessions/d/proxy/"}}
	if !distinctIdentities(lanes) || distinctIdentities(lanes[:3]) {
		t.Fatal("expected four authorized fixture identities")
	}
	for _, bad := range []lane{{Cookie: "d", Path: lanes[0].Path}, {Cookie: "a", Path: lanes[3].Path}, {Cookie: "", Path: lanes[3].Path}, {Cookie: "d", Path: "/api/engine"}} {
		lanes[3] = bad
		if distinctIdentities(lanes) {
			t.Fatal("invalid capacity subject accepted")
		}
	}
}

func TestDrainRefusalAccounting(t *testing.T) {
	expected := creditSample{State: "cancelled", Peak: 32768}
	sequence := []error{errEdgeBusy, errIdentityBusy, errProducerBusy, nil, nil}
	request := func(sample *creditSample) error {
		err := sequence[0]
		sequence = sequence[1:]
		if len(sequence) == 0 {
			*sample = expected
		} else {
			sample.State = "streaming"
		}
		return err
	}
	proof, err := observeDrain(t.Context(), request)
	if err != nil || proof.EdgeBusy != 1 || proof.IdentityBusy != 1 || proof.Sample != expected || len(sequence) != 0 {
		t.Fatalf("missing cancellation or invisible polling responses: %+v, %v", proof, err)
	}
	failure := errors.New("upstream 502")
	if _, err := observeDrain(t.Context(), func(*creditSample) error { return failure }); !errors.Is(err, failure) {
		t.Fatal("an unrelated failure was hidden during drain")
	}
}
