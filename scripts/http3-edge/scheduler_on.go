//go:build appengine_schedtrial

package main

import (
	"errors"
	"fmt"
	"os"
	"runtime"
	"strings"
)

// Set with -ldflags -X only for a private delivery trial. Only audit-
// builds accept diagnostics, and those can never run a timing arm.
// No new bootstrap fields or inherited environment. The real entry point
// owns one generation and exits immediately after the shutdown report.
var studyProcs string

func trialParallelism(cfg config, option string, automatic int) (int, error) {
	option, audit := strings.CutPrefix(option, "audit-")
	if !cfg.StaticLab || cfg.TLSProfile != hybridRequired || cfg.Advertise || cfg.Diagnostics != audit ||
		cfg.CreditDir != "" || !batchStatic || !leaseStatic || !h3Identity || studyPrivateReads || traceDelivery {
		return 0, errors.New("scheduling trial requires the private static delivery profile")
	}
	var limit int
	switch option {
	case "auto":
		return automatic, nil
	case "1":
		limit = 1
	case "2":
		limit = 2
	case "4":
		limit = 4
	default:
		return 0, errors.New("missing or unknown scheduling trial")
	}
	if limit > automatic {
		return 0, errors.New("scheduling trial cannot increase parallelism")
	}
	return limit, nil
}

func startSchedulingTrial(cfg config) (func() error, error) {
	automatic := runtime.GOMAXPROCS(0)
	selected, err := trialParallelism(cfg, studyProcs, automatic)
	if err != nil {
		return nil, err
	}
	if studyProcs != "auto" {
		runtime.GOMAXPROCS(selected)
	}
	initial := runtime.GOMAXPROCS(0)
	if initial != selected {
		return nil, errors.New("unexpected scheduling trial parallelism")
	}
	return func() error {
		final := runtime.GOMAXPROCS(0)
		if final != initial {
			return errors.New("scheduling trial parallelism changed")
		}
		_, err := fmt.Fprintf(os.Stderr,
			"app-engine edge scheduling {\"automatic\":%d,\"selected\":%d,\"final\":%d}\n", automatic, initial, final)
		return err
	}, nil
}
