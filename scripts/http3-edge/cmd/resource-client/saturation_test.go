package main

import "testing"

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
