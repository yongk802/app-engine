//go:build appengine_schedtrial

package main

import "testing"

func TestSchedulerRequiresPrivateDelivery(t *testing.T) {
	valid := config{StaticLab: true, TLSProfile: hybridRequired, UDP: true}
	reject := func(cfg config, option string, automatic int) {
		t.Helper()
		if n, err := trialParallelism(cfg, option, automatic); n != 0 || err == nil {
			t.Fatal("unsafe trial accepted")
		}
	}
	if !batchStatic || !leaseStatic || !h3Identity || studyPrivateReads || traceDelivery {
		reject(valid, "auto", 16)
		reject(valid, "2", 16)
		return
	}
	for _, udp := range []bool{true, false} {
		cfg := valid
		cfg.UDP = udp
		for option, want := range map[string]int{"auto": 16, "1": 1, "2": 2, "4": 4} {
			if n, err := trialParallelism(cfg, option, 16); err != nil || n != want {
				t.Fatalf("option %q got %d, %v", option, n, err)
			}
		}
	}
	for _, option := range []string{"", "0", "01", "-1", "2 ", "3", "8", "max"} {
		reject(valid, option, 16)
	}
	reject(valid, "4", 2)
	reject(valid, "audit-1", 16)
	check := valid
	check.Diagnostics = true
	if n, err := trialParallelism(check, "audit-2", 16); n != 2 || err != nil {
		t.Fatal("missing diagnostic-only treatment")
	}
	check.Advertise = true
	reject(check, "audit-2", 16)
	for _, change := range []func(*config){
		func(c *config) { c.StaticLab = false },
		func(c *config) { c.TLSProfile = "" },
		func(c *config) { c.Diagnostics = true },
		func(c *config) { c.CreditDir = "ineligible" },
		func(c *config) { c.Advertise = true },
	} {
		cfg := valid
		change(&cfg)
		reject(cfg, "2", 16)
		reject(cfg, "auto", 16)
	}
}
