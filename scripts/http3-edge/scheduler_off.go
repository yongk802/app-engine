//go:build !appengine_schedtrial

package main

func startSchedulingTrial(config) (func() error, error) {
	return nil, nil
}
