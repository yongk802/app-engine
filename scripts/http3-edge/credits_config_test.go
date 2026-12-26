package main

import (
	"bufio"
	"encoding/json"
	"strings"
	"testing"
)

func TestCreditProfileRefusesOrdinaryBootstrap(t *testing.T) {
	wire := map[string]any{
		"version": 1, "generation": testGeneration, "listen": "127.0.0.1:0",
		"upstream": "https://127.0.0.1:42181", "credit_directory": "/tmp",
	}
	for _, path := range []string{"/tmp", "", "../", creditRoot(t)} {
		wire["credit_directory"] = path
		raw, _ := json.Marshal(wire)
		_, _, err := readConfig(bufio.NewReaderSize(strings.NewReader(string(raw)+"\n"), maxBootstrapBytes))
		if (err == nil) != (path == "") {
			t.Errorf("incompatible credit profile accepted or rollback broken: %v", err)
		}
	}
}
